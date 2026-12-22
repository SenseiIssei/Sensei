//! `sensei-mcp`: waits next to the editor in place of `sensei mcp`.
//!
//! An editor starts one MCP server per session and keeps it for as long as the
//! session is open, and most sessions never call a tool. In Python that is 15 MB
//! each for waiting. This program answers the handshake and the tool list itself,
//! starts `sensei mcp` when a tool is called, and lets it go after five minutes
//! without a call. What such a call leaves behind (the originals, the savings)
//! is on disk, so the next one finds it.
//!
//!     sensei-mcp [mcp] [--idle-seconds N] [-- COMMAND ARGS...]
//!
//! COMMAND is the server to start, by default the `sensei` next to this file
//! with the argument `mcp`. With any other argument, or a configuration in which
//! the tools are not always the same, it steps aside and `sensei mcp` runs as if
//! it had been started directly.

mod backend;
mod generated;
mod platform;
mod protocol;

use std::ffi::OsString;
use std::io::{self, BufRead};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::time::Duration;

use backend::{Backend, send};
use protocol::{Action, Session};

const IDLE_SECONDS: u64 = 300;
const GATEWAY_PORT: u16 = 7000;

struct Server {
    program: PathBuf,
    args: Vec<OsString>,
}

impl Server {
    fn command(&self) -> Command {
        let mut command = Command::new(&self.program);
        command.args(&self.args);
        command
    }
}

fn main() {
    let mut idle = Duration::from_secs(IDLE_SECONDS);
    let mut server = Server {
        program: sibling(),
        args: vec!["mcp".into()],
    };
    let mut own = true;
    let mut native = true;

    let mut args = std::env::args_os().skip(1).peekable();
    args.next_if(|arg| arg == "mcp");
    while let Some(arg) = args.next() {
        if arg == "--" && args.peek().is_some() {
            server.program = args.next().unwrap_or_default().into();
            server.args = args.by_ref().collect();
            own = false;
        } else if arg == "--idle-seconds"
            && let Some(seconds) = args.peek().and_then(|s| s.to_str()?.parse().ok())
        {
            idle = Duration::from_secs(seconds);
            args.next();
        } else {
            // `--transport`, `--help` and whatever comes later are Python's.
            native = false;
            server.args.push(arg);
            server.args.extend(args.by_ref());
        }
    }

    let home = std::env::home_dir().map(|home| home.join(".sensei"));
    if !native || home.as_deref().is_none_or(needs_python) {
        match platform::replace(server.command()) {
            Ok(code) => std::process::exit(code),
            Err(error) => {
                eprintln!(
                    "sensei-mcp: cannot run {}: {error}",
                    server.program.display()
                );
                std::process::exit(1);
            }
        }
    }

    platform::settle();
    if own && let Some(home) = home {
        let program = server.program.clone();
        std::thread::spawn(move || revive_gateway(&home, program));
    }
    serve(&server, idle);
}

/// The `sensei` this program was installed with.
fn sibling() -> PathBuf {
    let name = format!("sensei{}", std::env::consts::EXE_SUFFIX);
    std::env::current_exe().map_or_else(|_| PathBuf::from(&name), |own| own.with_file_name(&name))
}

/// Whether the tools depend on something only the Python code knows: servers
/// behind Sensei, or directories it may read from. The rules are those of
/// `usable()` and `file_roots()` in the backend, read generously: when in doubt,
/// Python decides.
fn needs_python(home: &Path) -> bool {
    const SETTINGS: [&str; 2] = ["SENSEI_MCP_FILE_ROOTS", "SENSEI_MCP_SERVERS_FILE"];
    let set = |name: &OsString, value: &OsString| {
        let name = name.to_string_lossy().to_uppercase();
        !value.is_empty() && (name == "SENSEI_MCP_SDK" || SETTINGS.contains(&name.as_str()))
    };
    std::env::vars_os().any(|(name, value)| set(&name, &value))
        || home.join("mcp-servers.json").exists()
        || std::fs::read(home.join(".env")).is_ok_and(|bytes| {
            let text = String::from_utf8_lossy(&bytes).to_uppercase();
            text.lines()
                .filter(|line| !line.trim_start().starts_with('#'))
                .any(|line| SETTINGS.iter().any(|name| line.contains(name)))
        })
}

/// A tool wired to the gateway fails silently when that is gone, and the start
/// of a session is the moment to notice. `sensei start --if-needed` holds the
/// rules; this only spares the usual case, a gateway that answers, from starting
/// Python to find that out.
fn revive_gateway(home: &Path, sensei: PathBuf) {
    if home.join("stopped").exists() {
        return;
    }
    let port = std::fs::read_to_string(home.join("gateway.pid"))
        .ok()
        .and_then(|text| protocol::fields(&text)?.get("port")?.get().parse().ok())
        .unwrap_or(GATEWAY_PORT);
    let gateway = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    if TcpStream::connect_timeout(&gateway, Duration::from_millis(300)).is_ok() {
        return;
    }
    let mut command = Command::new(sensei);
    command
        .args(["start", "--if-needed"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    platform::hide_window(&mut command);
    let _ = command.status();
}

fn serve(server: &Server, idle: Duration) {
    let mut input = io::stdin().lock();
    let mut line = Vec::new();
    let mut session = Session::new();
    let mut backend: Option<Arc<Backend>> = None;

    loop {
        line.clear();
        line.shrink_to(64 * 1024); // a call can carry megabytes, waiting should not
        if !matches!(input.read_until(b'\n', &mut line), Ok(1..)) {
            break;
        }
        let text = line.trim_ascii();
        if text.is_empty() {
            continue;
        }
        // Not UTF-8 is not JSON: let it fail as that.
        let text = std::str::from_utf8(text).unwrap_or("?");
        match session.handle(text) {
            Action::Nothing => {}
            Action::Reply(reply) => send(&reply),
            Action::Call(id) => {
                if backend
                    .as_ref()
                    .is_some_and(|running| running.call(id, text))
                {
                    continue;
                }
                match Backend::start(server.command(), session.version, idle) {
                    Ok(started) => {
                        if !started.call(id, text) {
                            send(&protocol::tool_error(id, "Sensei's server did not start."));
                        }
                        backend = Some(started);
                    }
                    Err(error) => {
                        backend = None;
                        let program = server.program.display();
                        let text = format!("Sensei's server did not start: {program}: {error}");
                        send(&protocol::tool_error(id, &text));
                    }
                }
            }
        }
    }
    if let Some(running) = backend {
        running.finish();
    }
}
