use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

struct Scratch(PathBuf);

impl Scratch {
    fn new(test: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("mnr-torus-{}-{test}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        Self(dir)
    }
}

impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn generate(size: &str, output: &Path) {
    let script = Path::new(env!("CARGO_MANIFEST_DIR")).join("../scripts/generate_torus.py");
    let result = Command::new("python3")
        .arg(script)
        .arg(size)
        .arg(output)
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
}

fn validate(directory: &Path) -> Output {
    Command::new(env!("CARGO_BIN_EXE_experiment-runner"))
        .args(["--validate", "scenario.json"])
        .current_dir(directory)
        .env("PATH", "")
        .output()
        .unwrap()
}

#[test]
fn generated_torus_plans_are_deterministic_and_validate_without_runtime_commands() {
    let scratch = Scratch::new("deterministic");
    for (size, nodes, links) in [("4", 32, 48), ("6", 72, 108)] {
        let first = scratch.0.join(format!("{size}-a"));
        let second = scratch.0.join(format!("{size}-b"));
        generate(size, &first);
        generate(size, &second);
        let scenario = fs::read(first.join("scenario.json")).unwrap();
        assert_eq!(scenario, fs::read(second.join("scenario.json")).unwrap());
        let plan: Value = serde_json::from_slice(&scenario).unwrap();
        let mut configs = BTreeSet::new();
        for step in plan["steps"].as_array().unwrap() {
            if let Some(config) = step["frr"]["config"].as_str() {
                assert!(configs.insert(config));
                assert_eq!(
                    fs::read(first.join(config)).unwrap(),
                    fs::read(second.join(config)).unwrap()
                );
            }
        }
        assert_eq!(configs.len(), nodes / 2);
        let actual_links = plan["links"].as_array().unwrap();
        let side: usize = size.parse().unwrap();
        assert!(actual_links.contains(&json!({
            "a": format!("r0{}", side - 1),
            "b": "r00",
            "port_a": 1,
            "port_b": 2,
        })));
        assert!(actual_links.contains(&json!({
            "a": format!("r{}0", side - 1),
            "b": "r00",
            "port_a": 3,
            "port_b": 4,
        })));
        let result = validate(&first);
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        assert_eq!(
            serde_json::from_slice::<Value>(&result.stdout).unwrap(),
            json!({"scenario": format!("d09-torus-{size}x{size}"), "nodes": nodes, "links": links})
        );
        assert_eq!(fs::read_dir(&first).unwrap().count(), 2);
    }
}

#[test]
fn validate_rejects_duplicate_ports_and_missing_frr_configs() {
    let scratch = Scratch::new("invalid");
    let output = scratch.0.join("invalid");
    generate("4", &output);
    let path = output.join("scenario.json");
    let original = fs::read(&path).unwrap();
    let mut invalid: Value = serde_json::from_slice(&original).unwrap();
    invalid["links"][1]["port_a"] = json!(1);
    fs::write(&path, serde_json::to_vec(&invalid).unwrap()).unwrap();
    let result = validate(&output);
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("invalid or duplicate port r00:1"));

    fs::write(&path, original).unwrap();
    fs::remove_file(output.join("frr/r00.conf")).unwrap();
    let result = validate(&output);
    assert!(!result.status.success());
    assert!(String::from_utf8_lossy(&result.stderr).contains("FRR config for r00 at frr/r00.conf"));
    assert_eq!(fs::read_dir(&output).unwrap().count(), 2);
}
