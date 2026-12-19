//! Exercise argument parsing and the on-disk library in separate processes.
use anyhow::Result;
use serde_json::{Value, json};
use std::{fs, path::Path, process::Command};

fn invoke(root: &Path, args: &[&str], success: bool) -> Result<Value> {
    let out = Command::new(env!("CARGO_BIN_EXE_clipper"))
        .env("CLIPPER_NATIVE_HOME", root)
        .env_remove("CLIPPER_SHARED_HOME")
        .current_dir(root)
        .args(args)
        .output()?;
    assert_eq!(
        out.status.success(),
        success,
        "{args:?}: {}",
        String::from_utf8_lossy(&out.stderr)
    );
    if success {
        Ok(serde_json::from_slice(&out.stdout)?)
    } else {
        assert!(out.stdout.is_empty());
        assert!(!out.stderr.is_empty());
        Ok(Value::Null)
    }
}

#[test]
fn archive_and_restore_require_the_listed_revision_and_preserve_edits() -> Result<()> {
    let dir = tempfile::tempdir()?;
    let profile = dir.path();
    let source = profile.join("0.9 library.json");
    let data = json!({"schema":1, "scans":[{
        "scan_id":"one", "files":[{"path":"Practice 1.mp4", "info":{"duration":42.},
        "clips":[{"start":15.4,"end":26.7,"note":"Save this finish","tags":["final"]}]}]
    }]});
    fs::write(&source, data.to_string())?;
    let run = |args: &[&str]| invoke(profile, args, true);
    let fail = |args: &[&str]| invoke(profile, args, false);
    assert_eq!(run(&["import", "0.9 library.json"])?["imported"], 1);
    let library = run(&["library"])?;
    let summary = &library["scans"][0];
    let id = summary["id"].as_str().unwrap();
    let revision = summary["revision"].to_string();
    let review = run(&["library", id])?;
    fail(&["archive", id])?;
    fail(&["archive", id, "--revision", "2"])?;
    assert_eq!(run(&["library", id])?, review);
    assert_eq!(
        run(&["archive", id, "--revision", &revision])?["archived"],
        id
    );
    assert_eq!(run(&["library"])?["scans"], json!([]));
    assert_eq!(run(&["library", "--archived"])?, library);
    assert_eq!(run(&["import", "0.9 library.json"])?["skipped"], 1);
    fail(&["library", "--archived", id])?;
    fail(&["restore", id, "--revision", "2"])?;
    assert_eq!(&run(&["restore", id, "--revision", &revision])?, summary);
    assert_eq!(run(&["library", "--archived"])?["scans"], json!([]));
    assert_eq!(run(&["library", id])?, review);
    assert_eq!(fs::read_to_string(source)?, data.to_string());
    Ok(())
}
