//! The Python server behind a tool call: started when one arrives, stopped after
//! a while without any, replaced when it dies.
//!
//! Two threads exist while it runs and none when it does not. One hands its
//! answers on, the other sleeps until it has been idle long enough.

use std::collections::VecDeque;
use std::io::{self, BufRead, BufReader, Write};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::Value;

use crate::{platform, protocol};

/// How long a server that was told to end may take before it is made to.
const GRACE: Duration = Duration::from_secs(10);

pub struct Backend {
    state: Mutex<State>,
    changed: Condvar,
    /// Apart from `state`: writing a large call can take as long as the server
    /// is busy, and its answers have to get through meanwhile.
    stdin: Mutex<Option<ChildStdin>>,
    process: Mutex<Child>,
}

struct State {
    /// Calls without an answer yet: the id as it was sent, and parsed. Python
    /// may write the same id differently (`"A"` for `"\u0041"`).
    pending: VecDeque<(String, Value)>,
    last_used: Instant,
    /// Takes no more calls.
    closed: bool,
    /// Its output has ended and every call has been answered.
    gone: bool,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// One whole message to the client.
pub fn send(line: &str) {
    let mut out = io::stdout().lock();
    let sent = out
        .write_all(line.as_bytes())
        .and_then(|()| {
            if line.ends_with('\n') {
                Ok(())
            } else {
                out.write_all(b"\n")
            }
        })
        .and_then(|()| out.flush());
    if sent.is_err() {
        // Nobody is listening any more. The server ends with us.
        std::process::exit(0);
    }
}

impl Backend {
    /// Start the server and repeat the handshake the client had with us.
    pub fn start(mut command: Command, version: &str, idle: Duration) -> io::Result<Arc<Self>> {
        command.stdin(Stdio::piped()).stdout(Stdio::piped());
        platform::hide_window(&mut command);
        let mut child = command.spawn()?;
        platform::end_with_us(&child);
        let mut stdin = child.stdin.take().expect("piped");
        let stdout = child.stdout.take().expect("piped");
        // Fits into the pipe, so this cannot block. A server that is already
        // gone shows on its output.
        let _ = stdin.write_all(
            format!(
                "{{\"jsonrpc\":\"2.0\",\"id\":0,\"method\":\"initialize\",\"params\":\
                 {{\"protocolVersion\":\"{version}\",\"capabilities\":{{}},\"clientInfo\":\
                 {{\"name\":\"sensei-mcp\",\"version\":\"{}\"}}}}}}\n\
                 {{\"jsonrpc\":\"2.0\",\"method\":\"notifications/initialized\"}}\n",
                env!("SENSEI_VERSION")
            )
            .as_bytes(),
        );
        let backend = Arc::new(Self {
            state: Mutex::new(State {
                pending: VecDeque::new(),
                last_used: Instant::now(),
                closed: false,
                gone: false,
            }),
            changed: Condvar::new(),
            stdin: Mutex::new(Some(stdin)),
            process: Mutex::new(child),
        });
        let relay = Arc::clone(&backend);
        thread::spawn(move || relay.relay(stdout));
        let watch = Arc::clone(&backend);
        thread::spawn(move || watch.stop_when_idle(idle));
        Ok(backend)
    }

    /// Hand a call to the server. False when it takes none any more.
    pub fn call(&self, id: &str, line: &str) -> bool {
        {
            let mut state = lock(&self.state);
            if state.closed {
                return false;
            }
            // Before writing, so that neither the idle timer nor a crash can
            // miss this call.
            state.pending.push_back((id.into(), parsed(id)));
        }
        if let Some(stdin) = lock(&self.stdin).as_mut() {
            // On failure the server is gone, and `relay` answers the call.
            let _ = stdin
                .write_all(line.as_bytes())
                .and_then(|()| stdin.write_all(b"\n"))
                .and_then(|()| stdin.flush());
        }
        true
    }

    fn relay(&self, stdout: ChildStdout) {
        let mut reader = BufReader::new(stdout);
        let mut line = String::new();
        let mut greeted = false;
        // An unfinished last line is what a crash leaves behind.
        while matches!(reader.read_line(&mut line), Ok(1..)) && line.ends_with('\n') {
            if greeted {
                send(&line);
                self.answered(&line);
            }
            greeted = true; // the first line answers our own handshake
            line.clear();
            line.shrink_to(64 * 1024);
        }

        lock(&self.state).closed = true;
        lock(&self.stdin).take();
        {
            let mut process = lock(&self.process);
            let _ = process.kill();
            let _ = process.wait();
        }
        let mut state = lock(&self.state);
        let text = if greeted {
            "Sensei's server ended before it answered this call. The next call starts a new one."
        } else {
            "Sensei's server did not start. `sensei doctor` in a terminal says why."
        };
        for (id, _) in state.pending.drain(..) {
            send(&protocol::tool_error(&id, text));
        }
        state.gone = true;
        self.changed.notify_all();
    }

    fn answered(&self, line: &str) {
        let Some(id) = protocol::fields(line).and_then(|f| f.get("id").map(|id| parsed(id.get())))
        else {
            return;
        };
        let mut state = lock(&self.state);
        if let Some(at) = state.pending.iter().position(|(_, known)| *known == id) {
            state.pending.remove(at);
        }
        state.last_used = Instant::now();
        if state.pending.is_empty() {
            self.changed.notify_all();
        }
    }

    fn stop_when_idle(&self, idle: Duration) {
        let mut state = lock(&self.state);
        while !state.closed {
            let left = idle.saturating_sub(state.last_used.elapsed());
            state = if !state.pending.is_empty() {
                self.changed
                    .wait(state)
                    .unwrap_or_else(PoisonError::into_inner)
            } else if left.is_zero() {
                state.closed = true;
                state
            } else {
                self.changed
                    .wait_timeout(state, left)
                    .unwrap_or_else(PoisonError::into_inner)
                    .0
            };
        }
        drop(state);
        self.finish();
    }

    /// Let the server answer what it has, then end it. Returns when it is gone.
    pub fn finish(&self) {
        lock(&self.state).closed = true;
        lock(&self.stdin).take(); // end of input is how an MCP server is told
        let mut state = lock(&self.state);
        while !state.gone && !state.pending.is_empty() {
            state = self
                .changed
                .wait(state)
                .unwrap_or_else(PoisonError::into_inner);
        }
        let (state, waited) = self
            .changed
            .wait_timeout_while(state, GRACE, |state| !state.gone)
            .unwrap_or_else(PoisonError::into_inner);
        drop(state);
        if waited.timed_out() {
            let _ = lock(&self.process).kill();
        }
    }
}

fn parsed(id: &str) -> Value {
    serde_json::from_str(id).unwrap_or(Value::Null)
}
