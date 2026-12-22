//! What can be answered without Python. Mirrors `Server.handle` in
//! backend/sensei/mcp_stdio.py; tests/test_mcp_native.py compares the two.

use std::collections::BTreeMap;

use serde_json::value::RawValue;

use crate::generated::{ANSWERS, INITIALIZE, LATEST_VERSION, VERSIONS};

const PARSE_ERROR: i32 = -32700;
const INVALID_REQUEST: i32 = -32600;
const METHOD_NOT_FOUND: i32 = -32601;

/// The top level of a JSON object. The values stay unparsed text, so a tool
/// call with megabytes of arguments costs one pass over it and no copy.
pub type Fields<'a> = BTreeMap<String, &'a RawValue>;

pub fn fields(line: &str) -> Option<Fields<'_>> {
    serde_json::from_str(line).ok()
}

pub enum Action<'a> {
    Nothing,
    Reply(String),
    /// A tool call, for Python to answer. Carries the request's id.
    Call(&'a str),
}

pub struct Session {
    pub initialized: bool,
    /// The protocol version agreed on, repeated to Python when it starts.
    pub version: &'static str,
}

impl Session {
    pub fn new() -> Self {
        Self {
            initialized: false,
            version: LATEST_VERSION,
        }
    }

    pub fn handle<'a>(&mut self, line: &'a str) -> Action<'a> {
        if !line.starts_with('{') {
            let (code, text) = match serde_json::from_str::<&RawValue>(line) {
                Err(_) => (PARSE_ERROR, "Parse error"),
                Ok(_) if line.starts_with('[') => (INVALID_REQUEST, "Batches are not supported"),
                Ok(_) => (INVALID_REQUEST, "Invalid Request"),
            };
            return Action::Reply(error("null", code, text, None));
        }
        let Some(message) = fields(line) else {
            return Action::Reply(error("null", PARSE_ERROR, "Parse error", None));
        };
        let field = |name: &str| message.get(name).map(|value| value.get());

        if field("jsonrpc").and_then(string).as_deref() != Some("2.0") {
            return Action::Reply(error("null", INVALID_REQUEST, "Invalid Request", None));
        }
        let Some(raw_method) = field("method").filter(|m| *m != "null") else {
            return Action::Nothing; // a response to something we never send
        };
        let Some(id) = field("id") else {
            return Action::Nothing; // notifications: initialized, cancelled, progress
        };
        let params = field("params").filter(|p| !empty(p)).unwrap_or("{}");
        let method = match string(raw_method) {
            Some(method) if params.starts_with('{') => method,
            _ => return Action::Reply(error(id, INVALID_REQUEST, "Invalid Request", None)),
        };

        match method.as_str() {
            "initialize" => {
                let wanted = fields(params)
                    .and_then(|p| p.get("protocolVersion").and_then(|v| string(v.get())));
                self.version = VERSIONS
                    .iter()
                    .copied()
                    .find(|known| Some(*known) == wanted.as_deref())
                    .unwrap_or(LATEST_VERSION);
                self.initialized = true;
                let [before, between, after] = INITIALIZE;
                let version = env!("SENSEI_VERSION");
                Action::Reply(result(
                    id,
                    &[before, self.version, between, version, after].concat(),
                ))
            }
            "ping" => Action::Reply(result(id, "{}")),
            "tools/call" if self.initialized => Action::Call(id),
            name => match ANSWERS.iter().find(|(known, _)| *known == name) {
                Some((_, answer)) if self.initialized => Action::Reply(result(id, answer)),
                // Before `initialize` also: a newer client probing first, which
                // then falls back to it.
                _ => Action::Reply(error(
                    id,
                    METHOD_NOT_FOUND,
                    "Method not found",
                    Some(raw_method),
                )),
            },
        }
    }
}

fn string(raw: &str) -> Option<String> {
    serde_json::from_str(raw).ok()
}

/// What Python's `params or {}` treats as absent.
fn empty(raw: &str) -> bool {
    match raw.as_bytes()[0] {
        b'"' => raw == "\"\"",
        b'[' => raw[1..raw.len() - 1].trim().is_empty(),
        b'{' | b't' => false,
        b'n' | b'f' => true,
        _ => raw.parse() == Ok(0.0),
    }
}

fn result(id: &str, result: &str) -> String {
    [
        r#"{"jsonrpc":"2.0","id":"#,
        id,
        r#","result":"#,
        result,
        "}",
    ]
    .concat()
}

fn error(id: &str, code: i32, message: &str, data: Option<&str>) -> String {
    let data = data.map(|d| format!(r#","data":{d}"#)).unwrap_or_default();
    format!(
        r#"{{"jsonrpc":"2.0","id":{id},"error":{{"code":{code},"message":"{message}"{data}}}}}"#
    )
}

/// A failed tool call, in the form a model gets to read.
pub fn tool_error(id: &str, text: &str) -> String {
    let text = serde_json::Value::from(text);
    result(
        id,
        &format!(r#"{{"content":[{{"type":"text","text":{text}}}],"isError":true}}"#),
    )
}
