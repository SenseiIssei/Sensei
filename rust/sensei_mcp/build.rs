//! One version for both programs: the one in backend/sensei/__init__.py.

fn main() {
    let source = "../../backend/sensei/__init__.py";
    println!("cargo::rerun-if-changed={source}");
    println!("cargo::rerun-if-changed=build.rs");
    let text = std::fs::read_to_string(source).expect("backend/sensei/__init__.py");
    let version = text
        .lines()
        .find_map(|line| line.strip_prefix("__version__ = \"")?.split('"').next())
        .expect("__version__ in backend/sensei/__init__.py");
    println!("cargo::rustc-env=SENSEI_VERSION={version}");
}
