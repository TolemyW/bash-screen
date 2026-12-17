//! Who is calling, as told to the host with every request, and what the host
//! tells the caller in return about the others on the same session.
//!
//! Each command is a process of its own, so the name comes from what stays
//! the same from one command to the next: `BASH_SCREEN_AGENT` when it is set,
//! otherwise the program that runs the commands, found by walking up the
//! process tree past shells and wrappers (`claude-4242`, `codex-917`).

use serde_json::Value;
use std::process::Command;
use std::sync::{Mutex, OnceLock};

/// Processes that only pass a command on: the caller is above them.
const PASSERS_ON: &[&str] = &[
    "sh",
    "bash",
    "zsh",
    "fish",
    "dash",
    "ksh",
    "tcsh",
    "csh",
    "env",
    "timeout",
    "gtimeout",
    "nohup",
    "sudo",
    "xargs",
    "time",
    "script",
    "login",
    "bash-screen",
];

/// The name this process gives the host.
pub fn name() -> &'static str {
    static NAME: OnceLock<String> = OnceLock::new();
    NAME.get_or_init(|| {
        if let Some(name) = std::env::var("BASH_SCREEN_AGENT")
            .ok()
            .map(|n| n.trim().to_string())
            .filter(|n| !n.is_empty())
        {
            return name;
        }
        program_above().unwrap_or_else(|| "anonymous".to_string())
    })
}

/// The nearest process above this one that is not a shell or a wrapper, as
/// `<program>-<pid>`.
fn program_above() -> Option<String> {
    let listing = Command::new("ps")
        .args(["-A", "-o", "pid=,ppid=,comm="])
        .output()
        .ok()?;
    let table = parse_ps(&String::from_utf8_lossy(&listing.stdout));
    caller_in(&table, std::os::unix::process::parent_id())
}

fn parse_ps(listing: &str) -> Vec<(u32, u32, String)> {
    listing
        .lines()
        .filter_map(|line| {
            let mut parts = line.split_whitespace();
            let pid = parts.next()?.parse().ok()?;
            let ppid = parts.next()?.parse().ok()?;
            let command: Vec<&str> = parts.collect();
            Some((pid, ppid, command.join(" ")))
        })
        .collect()
}

fn caller_in(table: &[(u32, u32, String)], start: u32) -> Option<String> {
    let mut pid = start;
    for _ in 0..32 {
        let (_, parent, command) = table.iter().find(|(p, _, _)| *p == pid)?;
        let program = command
            .rsplit('/')
            .next()
            .unwrap_or(command)
            .trim_start_matches('-');
        if !PASSERS_ON.contains(&program) {
            return Some(format!("{program}-{pid}"));
        }
        if *parent <= 1 {
            return None;
        }
        pid = *parent;
    }
    None
}

/// Lines the host sent along with a reply, kept until the command ends.
static TOLD: Mutex<Vec<String>> = Mutex::new(Vec::new());

/// Keep what a reply says besides its answer: windows brought forward, and
/// what others did on the session since this caller's last command.
pub fn heard(reply: &Value) {
    let mut told = TOLD.lock().unwrap();
    for note in reply["notes"].as_array().into_iter().flatten() {
        if let Some(note) = note.as_str() {
            told.push(format!("({note})"));
        }
    }
    let others: Vec<&str> = reply["others"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .collect();
    if !others.is_empty() {
        told.push("others on this session since your last command:".to_string());
        told.extend(others.iter().map(|line| format!("  {line}")));
    }
}

/// What the host told this command, in order.
pub fn told() -> Vec<String> {
    std::mem::take(&mut *TOLD.lock().unwrap())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_caller_is_the_first_program_above_the_shells() {
        let table = parse_ps(
            "  1     0 /sbin/launchd\n  4242     1 /usr/local/bin/claude\n  5000  4242 /bin/zsh\n  5001  5000 -bash\n",
        );
        assert_eq!(caller_in(&table, 5001).as_deref(), Some("claude-4242"));
        assert_eq!(caller_in(&table, 4242).as_deref(), Some("claude-4242"));
        assert_eq!(caller_in(&table, 77), None);
    }

    #[test]
    fn notes_and_others_are_kept_in_order() {
        heard(&serde_json::json!({
            "notes": ["brought the window \"A\" forward"],
            "others": ["codex-9: click e4 at 10,20"],
        }));
        assert_eq!(
            told(),
            vec![
                "(brought the window \"A\" forward)",
                "others on this session since your last command:",
                "  codex-9: click e4 at 10,20",
            ]
        );
        assert!(told().is_empty());
    }
}
