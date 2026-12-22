//! What Windows and Unix do differently: consoles, inherited handles, and
//! children that must not outlive us.

#[cfg(all(windows, target_env = "msvc", not(target_feature = "crt-static")))]
compile_error!("build this from inside rust/sensei_mcp, so that .cargo/config.toml applies");

#[cfg(windows)]
mod imp {
    use std::ffi::c_void;
    use std::io;
    use std::os::windows::io::AsRawHandle;
    use std::os::windows::process::CommandExt;
    use std::process::{Child, Command};
    use std::sync::OnceLock;

    type Handle = *mut c_void;

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    const HANDLE_FLAG_INHERIT: u32 = 1;
    const STD_HANDLES: [u32; 3] = [-10i32 as u32, -11i32 as u32, -12i32 as u32];
    const EXTENDED_LIMIT_INFORMATION: i32 = 9;
    const LIMIT_BREAKAWAY_OK: u32 = 0x0800;
    const LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x2000;

    #[repr(C)]
    #[derive(Default)]
    struct ExtendedLimits {
        process_time: i64,
        job_time: i64,
        flags: u32,
        min_working_set: usize,
        max_working_set: usize,
        active_processes: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
        io_counters: [u64; 6],
        process_memory: usize,
        job_memory: usize,
        peak_process_memory: usize,
        peak_job_memory: usize,
    }

    #[link(name = "kernel32")]
    unsafe extern "system" {
        fn GetStdHandle(which: u32) -> Handle;
        fn SetHandleInformation(handle: Handle, mask: u32, flags: u32) -> i32;
        fn GetConsoleMode(handle: Handle, mode: *mut u32) -> i32;
        fn GetConsoleCP() -> u32;
        fn FreeConsole() -> i32;
        fn CreateJobObjectW(attributes: *const c_void, name: *const u16) -> Handle;
        fn SetInformationJobObject(job: Handle, class: i32, info: *const c_void, size: u32) -> i32;
        fn AssignProcessToJobObject(job: Handle, process: Handle) -> i32;
    }

    pub fn settle() {
        // SAFETY: plain calls on our own standard handles; an invalid handle
        // makes them fail and nothing else.
        unsafe {
            let handles = STD_HANDLES.map(|which| GetStdHandle(which));
            let mut mode = 0;
            // A started console program gets a console host process of its own,
            // for a window nobody sees. With pipes on all sides it can go.
            if handles.iter().all(|h| GetConsoleMode(*h, &mut mode) == 0) {
                FreeConsole();
            }
            // Not for our children: a gateway started from here outlives this
            // session, and would keep the client's pipes open.
            for handle in handles {
                SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0);
            }
        }
    }

    pub fn hide_window(command: &mut Command) {
        command.creation_flags(CREATE_NO_WINDOW);
    }

    /// A job that ends its processes when its last handle closes, which Windows
    /// does for us however we end. What asks to leave the job may: the gateway.
    fn job() -> usize {
        static JOB: OnceLock<usize> = OnceLock::new();
        *JOB.get_or_init(|| {
            let limits = ExtendedLimits {
                flags: LIMIT_KILL_ON_JOB_CLOSE | LIMIT_BREAKAWAY_OK,
                ..Default::default()
            };
            // SAFETY: `limits` has the layout of JOBOBJECT_EXTENDED_LIMIT_INFORMATION
            // and outlives the call. The handle is kept until the process ends.
            unsafe {
                let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
                SetInformationJobObject(
                    job,
                    EXTENDED_LIMIT_INFORMATION,
                    (&raw const limits).cast(),
                    size_of::<ExtendedLimits>() as u32,
                );
                job as usize
            }
        })
    }

    pub fn end_with_us(child: &Child) {
        // SAFETY: both handles are open. Failing costs the safety net only: the
        // server still ends when its input does.
        unsafe { AssignProcessToJobObject(job() as Handle, child.as_raw_handle()) };
    }

    /// Become `command`, as far as Windows has that: wait, and end as it ended.
    pub fn replace(mut command: Command) -> io::Result<i32> {
        // SAFETY: no arguments. Zero means we have no console to share, and a
        // console program would open a window of its own.
        if unsafe { GetConsoleCP() } == 0 {
            hide_window(&mut command);
        }
        let mut child = command.spawn()?;
        end_with_us(&child);
        Ok(child.wait()?.code().unwrap_or(1))
    }
}

#[cfg(unix)]
mod imp {
    use std::io;
    use std::os::unix::process::CommandExt;
    use std::process::{Child, Command};

    pub fn settle() {}

    pub fn hide_window(_: &mut Command) {}

    /// Nothing to do: only we hold the other end of its input, so it reads the
    /// end of it as soon as we are gone, however we went.
    pub fn end_with_us(_: &Child) {}

    pub fn replace(mut command: Command) -> io::Result<i32> {
        Err(command.exec())
    }
}

pub use imp::{end_with_us, hide_window, replace, settle};
