//! Pictures for viewers. Every preview on this machine asks through here, so
//! that viewers of one screen share one request to the host, and all viewers
//! of a host together use only a few of the sessions its SSH connection
//! allows. The rest stay free for commands.

use anyhow::{anyhow, Result};
use serde_json::{json, Value};
use std::fs::{File, OpenOptions};
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

/// How many pictures may be on their way from one host at a time. sshd allows
/// ten sessions on one connection unless it is configured otherwise.
pub const SLOTS: usize = 3;
/// How long a viewer waits for a picture, its wait for other viewers included.
pub const PATIENCE: Duration = Duration::from_secs(15);
/// The least time a request to the host is given once its turn has come.
const LEAST: Duration = Duration::from_secs(3);
const RETRY: Duration = Duration::from_millis(20);

/// A file lock, held until dropped. It also ends with the process, however
/// that goes.
struct Lock(#[allow(dead_code)] File);

impl Lock {
    fn try_take(path: &Path) -> Result<Option<Lock>> {
        let file = OpenOptions::new()
            .create(true)
            .truncate(false)
            .write(true)
            .open(path)?;
        let taken = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0;
        Ok(taken.then_some(Lock(file)))
    }
}

/// Try until it works or the time is up.
fn until<T>(
    deadline: Instant,
    mut attempt: impl FnMut() -> Result<Option<T>>,
) -> Result<Option<T>> {
    loop {
        if let Some(found) = attempt()? {
            return Ok(Some(found));
        }
        if Instant::now() >= deadline {
            return Ok(None);
        }
        std::thread::sleep(RETRY);
    }
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |since| since.as_millis() as u64)
}

/// A short name for files about `parts`, which may hold any characters.
pub fn key(parts: &[&str]) -> String {
    let mut hash: u64 = 0xcbf29ce484222325;
    for part in parts {
        for byte in part.bytes().chain([0]) {
            hash = (hash ^ byte as u64).wrapping_mul(0x100000001b3);
        }
    }
    format!("{hash:016x}")
}

/// Where the files of one screen are: `<dir>/view-<screen>.<what>`.
fn file(dir: &Path, screen: &str, what: &str) -> PathBuf {
    dir.join(format!("view-{screen}.{what}"))
}

/// Note that something was done to `screen` from this machine: a picture that
/// was asked for before this moment is not shared with a later request.
pub fn changed(dir: &Path, screen: &str) {
    let _ = std::fs::write(file(dir, screen, "changed"), now_ms().to_string());
}

fn changed_at(dir: &Path, screen: &str) -> u64 {
    std::fs::read_to_string(file(dir, screen, "changed"))
        .ok()
        .and_then(|text| text.trim().parse().ok())
        .unwrap_or(0)
}

/// Answer `request` for a viewer of `screen` on `host`, with `fetch` or with
/// the answer another viewer got while this one waited for it.
///
/// Requests of one `kind` for one screen go to the host one at a time. A
/// request that waited for another finds its answer ready if that one asked
/// the same and nothing was done to the screen from here since. At most
/// `SLOTS` requests are on their way to one host at a time, whatever their
/// screens. `fetch` is told how long it may take.
pub fn shared(
    dir: &Path,
    host: &str,
    screen: &str,
    kind: &str,
    request: &Value,
    patience: Duration,
    fetch: impl FnOnce(Duration) -> Result<Value>,
) -> Result<Value> {
    let arrived = now_ms();
    let deadline = Instant::now() + patience;
    let slow = || {
        anyhow!(
            "no picture for {} s: earlier requests for one are still waiting for the host",
            patience.as_secs()
        )
    };
    let answer = file(dir, screen, &format!("{kind}.json"));
    let wanted = file(dir, screen, &format!("{kind}.wanted"));
    let turn_file = file(dir, screen, &format!("{kind}.lock"));
    let mut waited = false;
    let turn = until(deadline, || {
        let turn = Lock::try_take(&turn_file)?;
        if turn.is_none() && !waited {
            // Tells the one that holds the turn to leave its answer behind.
            waited = true;
            let _ = std::fs::write(&wanted, b"");
        }
        Ok(turn)
    })?
    .ok_or_else(slow)?;
    if waited {
        let left: Option<Value> = std::fs::read(&answer)
            .ok()
            .and_then(|bytes| serde_json::from_slice(&bytes).ok());
        if let Some(left) = left {
            let fresh = left["finished"].as_u64().is_some_and(|at| at >= arrived)
                && left["started"]
                    .as_u64()
                    .is_some_and(|at| at > changed_at(dir, screen));
            if fresh && left["request"] == *request {
                return Ok(left["reply"].clone());
            }
        }
    }
    let slot = until(deadline, || {
        for number in 0..SLOTS {
            let path = dir.join(format!("view-host-{host}.slot{number}"));
            if let Some(slot) = Lock::try_take(&path)? {
                return Ok(Some(slot));
            }
        }
        Ok(None)
    })?
    .ok_or_else(slow)?;
    let started = now_ms();
    let left = deadline
        .saturating_duration_since(Instant::now())
        .max(LEAST);
    let reply = fetch(left)?;
    drop(slot);
    if std::fs::remove_file(&wanted).is_ok() {
        // Written beside its place and moved there, so that it is never read half-written.
        let entry =
            json!({"request": request, "started": started, "finished": now_ms(), "reply": reply});
        let beside = file(dir, screen, &format!("{kind}.{}.part", std::process::id()));
        if std::fs::write(&beside, entry.to_string()).is_ok() {
            let _ = std::fs::rename(&beside, &answer);
        }
    } else {
        // Nobody waited: no picture of the screen stays on disk.
        let _ = std::fs::remove_file(&answer);
    }
    drop(turn);
    Ok(reply)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::{Arc, Barrier};

    fn scratch(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("bash-screen-sharing-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    /// Run `count` viewers at once; each asks `ask(index)` for `(screen, request)`.
    /// Returns their answers, how many reached the host, and the most that
    /// were there at the same time.
    fn viewers(
        dir: &Path,
        count: usize,
        took: Duration,
        ask: fn(usize) -> (String, Value),
    ) -> (Vec<Value>, usize, usize) {
        let fetched = Arc::new(AtomicUsize::new(0));
        let inside = Arc::new(AtomicUsize::new(0));
        let most = Arc::new(AtomicUsize::new(0));
        let together = Arc::new(Barrier::new(count));
        let threads: Vec<_> = (0..count)
            .map(|index| {
                let (dir, fetched, inside, most, together) = (
                    dir.to_path_buf(),
                    fetched.clone(),
                    inside.clone(),
                    most.clone(),
                    together.clone(),
                );
                std::thread::spawn(move || {
                    let (screen, request) = ask(index);
                    together.wait();
                    shared(
                        &dir,
                        "host",
                        &screen,
                        "look",
                        &request,
                        Duration::from_secs(10),
                        |_| {
                            let number = fetched.fetch_add(1, Ordering::SeqCst) + 1;
                            most.fetch_max(
                                inside.fetch_add(1, Ordering::SeqCst) + 1,
                                Ordering::SeqCst,
                            );
                            std::thread::sleep(took);
                            inside.fetch_sub(1, Ordering::SeqCst);
                            Ok(json!({"picture": number}))
                        },
                    )
                    .unwrap()
                })
            })
            .collect();
        let answers = threads.into_iter().map(|t| t.join().unwrap()).collect();
        (
            answers,
            fetched.load(Ordering::SeqCst),
            most.load(Ordering::SeqCst),
        )
    }

    #[test]
    fn viewers_of_one_screen_that_ask_together_share_one_request() {
        let dir = scratch("share");
        let (answers, fetched, most) = viewers(&dir, 6, Duration::from_millis(300), |_| {
            ("screen".into(), json!({"cmd": "look", "scale": 0.5}))
        });
        assert_eq!((fetched, most), (1, 1));
        assert!(answers
            .iter()
            .all(|answer| *answer == json!({"picture": 1})));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn a_viewer_that_asks_for_something_else_gets_its_own_answer_after_the_other() {
        let dir = scratch("differ");
        let (answers, fetched, most) = viewers(&dir, 2, Duration::from_millis(150), |index| {
            ("screen".into(), json!({"cmd": "look", "scale": index}))
        });
        assert_eq!((fetched, most), (2, 1));
        assert_ne!(answers[0], answers[1]);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn viewers_of_many_screens_reach_the_host_a_few_at_a_time() {
        let dir = scratch("slots");
        let (_, fetched, most) = viewers(&dir, SLOTS + 4, Duration::from_millis(150), |index| {
            (format!("screen{index}"), json!({"cmd": "look"}))
        });
        assert_eq!(fetched, SLOTS + 4);
        assert_eq!(most, SLOTS);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn an_answer_from_before_an_action_is_not_shared() {
        let dir = scratch("changed");
        let request = json!({"cmd": "look"});
        let first = {
            let (dir, request) = (dir.clone(), request.clone());
            std::thread::spawn(move || {
                shared(&dir, "host", "screen", "look", &request, PATIENCE, |_| {
                    std::thread::sleep(Duration::from_millis(400));
                    Ok(json!("before"))
                })
                .unwrap()
            })
        };
        std::thread::sleep(Duration::from_millis(100));
        changed(&dir, "screen");
        let second = shared(&dir, "host", "screen", "look", &request, PATIENCE, |_| {
            Ok(json!("after"))
        });
        assert_eq!(first.join().unwrap(), json!("before"));
        assert_eq!(second.unwrap(), json!("after"));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn a_viewer_gives_up_when_the_one_before_it_gets_no_answer() {
        let dir = scratch("stuck");
        let request = json!({"cmd": "look"});
        let stuck = {
            let (dir, request) = (dir.clone(), request.clone());
            std::thread::spawn(move || {
                shared(&dir, "host", "screen", "look", &request, PATIENCE, |_| {
                    std::thread::sleep(Duration::from_millis(600));
                    Ok(json!(1))
                })
            })
        };
        std::thread::sleep(Duration::from_millis(100));
        let reached = AtomicUsize::new(0);
        let gave_up = shared(
            &dir,
            "host",
            "screen",
            "look",
            &request,
            Duration::from_millis(200),
            |_| {
                reached.fetch_add(1, Ordering::SeqCst);
                Ok(json!(2))
            },
        );
        assert!(gave_up.unwrap_err().to_string().contains("no picture for"));
        assert_eq!(reached.load(Ordering::SeqCst), 0);
        stuck.join().unwrap().unwrap();
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn a_lone_viewer_leaves_no_picture_behind() {
        let dir = scratch("alone");
        let request = json!({"cmd": "look"});
        for _ in 0..2 {
            shared(&dir, "host", "screen", "look", &request, PATIENCE, |_| {
                Ok(json!("picture"))
            })
            .unwrap();
        }
        assert!(!file(&dir, "screen", "look.json").exists());
        let _ = std::fs::remove_dir_all(dir);
    }
}
