mod rules;

use serde::Deserialize;
use std::env;
use std::path::{Path, PathBuf};
use std::process::{self, Command};

use rules::{MODEL_BUFFER_PACKAGE, require_non_empty_file, verify_rules};

type TaskResult<T> = Result<T, String>;

#[derive(Debug, Deserialize)]
struct CargoMetadata {
    target_directory: PathBuf,
}

fn main() {
    if let Err(error) = run() {
        eprintln!("xtask: FAIL: {error}");
        process::exit(1);
    }
}

fn run() -> TaskResult<()> {
    let mut arguments = env::args().skip(1);
    let command = arguments.next().ok_or_else(|| {
        "missing command; expected rules|fmt|check|test|python-ci|ci|doctor|deps|gil-policy"
            .to_owned()
    })?;
    if arguments.next().is_some() {
        return Err("xtask commands do not accept positional arguments".to_owned());
    }

    let repository_root = repository_root()?;
    println!("xtask workspace: {}", repository_root.display());
    match command.as_str() {
        "rules" => verify_rules(&repository_root),
        "fmt" => run_fmt(&repository_root),
        "check" => run_check(&repository_root),
        "test" => run_tests(&repository_root),
        "python-ci" => run_python_ci(&repository_root),
        "ci" => run_ci(&repository_root),
        "doctor" => run_doctor(&repository_root),
        "deps" => run_deps(&repository_root),
        "gil-policy" => run_gil_policy_probe(&repository_root),
        _ => Err(format!("unknown xtask command: {command}")),
    }
}

fn repository_root() -> TaskResult<PathBuf> {
    // A shared Cargo target can reuse an xtask built in a different worktree.
    let start = match env::var_os("CARGO_MANIFEST_DIR") {
        Some(path) => PathBuf::from(path),
        None => env::current_dir().map_err(|error| error.to_string())?,
    };
    start
        .ancestors()
        .find(|dir| dir.join("native/xtask/Cargo.toml").is_file())
        .map(Path::to_path_buf)
        .ok_or_else(|| "cannot locate the Alexandria workspace for xtask".to_owned())
}

fn run_fmt(repository_root: &Path) -> TaskResult<()> {
    run_command(
        repository_root,
        "cargo",
        &[
            "fmt",
            "--manifest-path",
            "native/Cargo.toml",
            "--all",
            "--",
            "--check",
        ],
    )?;
    println!("fmt: PASS");
    Ok(())
}

fn run_check(repository_root: &Path) -> TaskResult<()> {
    let python = backend_python_executable(repository_root)?;
    let environment = [("PYO3_PYTHON", python.to_string_lossy().into_owned())];
    run_command_with_environment(
        repository_root,
        "cargo",
        &[
            "check",
            "--manifest-path",
            "native/Cargo.toml",
            "--workspace",
            "--all-targets",
        ],
        &environment,
    )?;
    run_command_with_environment(
        repository_root,
        "cargo",
        &[
            "clippy",
            "--manifest-path",
            "native/Cargo.toml",
            "--workspace",
            "--all-targets",
            "--",
            "-D",
            "warnings",
        ],
        &environment,
    )?;
    println!("check: PASS");
    Ok(())
}

fn run_tests(repository_root: &Path) -> TaskResult<()> {
    let python = backend_python_executable(repository_root)?;
    let environment = [("PYO3_PYTHON", python.to_string_lossy().into_owned())];
    run_command_with_environment(
        repository_root,
        "cargo",
        &[
            "test",
            "--manifest-path",
            "native/Cargo.toml",
            "--workspace",
            "--all-targets",
        ],
        &environment,
    )?;
    run_command(
        repository_root,
        "cargo",
        &[
            "test",
            "--manifest-path",
            "native/Cargo.toml",
            "--locked",
            "-p",
            MODEL_BUFFER_PACKAGE,
            "--doc",
        ],
    )?;
    run_command(
        repository_root,
        "cargo",
        &[
            "test",
            "--manifest-path",
            "native/Cargo.toml",
            "--locked",
            "-p",
            "fastembed",
            "--lib",
            "owned_initializer_",
        ],
    )?;
    run_document_analysis_ffi_parity(repository_root, &python)?;
    println!("test: PASS");
    Ok(())
}

fn run_python_ci(repository_root: &Path) -> TaskResult<()> {
    let python = backend_python_executable(repository_root)?;
    let target_directory = cargo_target_directory(repository_root)?;
    let library = build_debug_python_extension(repository_root, &python, &target_directory)?;
    let environment = [(
        "HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY",
        library.to_string_lossy().into_owned(),
    )];
    run_command_with_environment(
        repository_root,
        "make",
        &["-C", "backend", "ci"],
        &environment,
    )?;
    println!("python-ci: PASS");
    Ok(())
}

fn run_gil_policy_probe(repository_root: &Path) -> TaskResult<()> {
    let python = env::var("ALEXANDRIA_FREE_THREADED_PYTHON").map_err(|error| {
        format!(
            "gil-policy: set ALEXANDRIA_FREE_THREADED_PYTHON to an already-installed CPython 3.14t interpreter: {error}"
        )
    })?;
    let python_path = Path::new(&python);
    if !python_path.is_absolute() || !python_path.is_file() {
        return Err(format!(
            "gil-policy: interpreter path must be absolute and already installed: {}",
            python_path.display()
        ));
    }
    run_command(
        repository_root,
        &python,
        &["-I", "native/tests/pyo3_gil_policy_probe.py"],
    )?;
    println!("gil-policy: PASS");
    Ok(())
}

fn run_document_analysis_ffi_parity(repository_root: &Path, python: &Path) -> TaskResult<()> {
    require_ffi_parity_artifacts(repository_root)?;
    let target_directory = cargo_target_directory(repository_root)?;
    let expected_library = native_python_library_path(&target_directory, "debug");
    run_native_import_mode_contract(repository_root, python, &expected_library, "linked")?;
    let library = build_debug_python_extension(repository_root, python, &target_directory)?;
    run_native_import_mode_contract(repository_root, python, &library, "extension")?;
    run_ffi_parity_scripts(repository_root, &library)
}

fn run_native_import_mode_contract(
    repository_root: &Path,
    python: &Path,
    library: &Path,
    mode: &str,
) -> TaskResult<()> {
    run_command(
        repository_root,
        &python.to_string_lossy(),
        &[
            "native/tests/native_import_mode_contract.py",
            &library.to_string_lossy(),
            "--mode",
            mode,
        ],
    )
}

fn cargo_target_directory(repository_root: &Path) -> TaskResult<PathBuf> {
    let output = Command::new("cargo")
        .args([
            "metadata",
            "--locked",
            "--no-deps",
            "--format-version",
            "1",
            "--manifest-path",
            "native/Cargo.toml",
        ])
        .current_dir(repository_root)
        .output()
        .map_err(|error| format!("failed to inspect native Cargo metadata: {error}"))?;
    if !output.status.success() {
        return Err(format!(
            "native Cargo metadata failed with status {}: {}",
            output.status,
            String::from_utf8_lossy(&output.stderr).trim()
        ));
    }
    let metadata: CargoMetadata = serde_json::from_slice(&output.stdout)
        .map_err(|error| format!("failed to parse native Cargo metadata: {error}"))?;
    if !metadata.target_directory.is_absolute() {
        return Err(format!(
            "native Cargo metadata returned a non-absolute target directory: {}",
            metadata.target_directory.display()
        ));
    }
    Ok(metadata.target_directory)
}

fn native_python_library_path(target_directory: &Path, profile: &str) -> PathBuf {
    target_directory.join(profile).join(format!(
        "{}heterarchy_alexandria_native{}",
        env::consts::DLL_PREFIX,
        env::consts::DLL_SUFFIX,
    ))
}

fn require_ffi_parity_artifacts(repository_root: &Path) -> TaskResult<()> {
    for relative_path in [
        "native/tests/native_import_mode_contract.py",
        "native/corpora/document_analysis/v1/cases.json",
        "native/tests/document_analysis_ffi_parity.py",
        "native/corpora/chunking/v1/cases.json",
        "native/tests/markdown_chunking_ffi_parity.py",
        "native/corpora/link_extraction/v1/cases.json",
        "native/tests/reference_extraction_ffi_parity.py",
        "native/corpora/fingerprint/v1/cases.json",
        "native/corpora/graph_compute/v1/cases.json",
        "native/tests/graph_compute_ffi_parity.py",
        "native/tests/graph_candidate_selection_ffi_parity.py",
        "native/corpora/bulk_embedding/v1/cases.json",
        "native/corpora/bulk_embedding/v1/python_fastembed_numerical_baseline.json",
        "native/corpora/retrieval_kernel/v1/cases.json",
        "native/tests/retrieval_kernel_ffi_parity.py",
        "native/golden/context_reindex_manifest.v1.json",
    ] {
        require_non_empty_file(repository_root, relative_path)?;
    }
    Ok(())
}

fn build_debug_python_extension(
    repository_root: &Path,
    python: &Path,
    target_directory: &Path,
) -> TaskResult<PathBuf> {
    let build_environment = [
        ("PYO3_PYTHON", python.to_string_lossy().into_owned()),
        ("PYO3_BUILD_EXTENSION_MODULE", "1".to_owned()),
    ];
    run_command_with_environment(
        repository_root,
        "cargo",
        &[
            "build",
            "--manifest-path",
            "native/Cargo.toml",
            "-p",
            "heterarchy-alexandria-py",
        ],
        &build_environment,
    )?;
    let library = native_python_library_path(target_directory, "debug");
    if !library.is_file() {
        return Err(format!(
            "native Python extension artifact is missing: {}",
            library.display()
        ));
    }
    Ok(library)
}

fn run_ffi_parity_scripts(repository_root: &Path, library: &Path) -> TaskResult<()> {
    let parity_environment = [(
        "HETERARCHY_ALEXANDRIA_NATIVE_LIBRARY",
        library.to_string_lossy().into_owned(),
    )];
    for script in [
        "../native/tests/document_analysis_ffi_parity.py",
        "../native/tests/markdown_chunking_ffi_parity.py",
        "../native/tests/reference_extraction_ffi_parity.py",
        "../native/tests/graph_compute_ffi_parity.py",
        "../native/tests/graph_candidate_selection_ffi_parity.py",
        "../native/tests/retrieval_kernel_ffi_parity.py",
    ] {
        run_command_with_environment(
            &repository_root.join("backend"),
            "uv",
            &["run", "--no-editable", "python", script],
            &parity_environment,
        )?;
    }
    Ok(())
}

fn backend_python_executable(repository_root: &Path) -> TaskResult<PathBuf> {
    for relative_path in [
        "backend/.venv/bin/python3",
        "backend/.venv/bin/python",
        "backend/.venv/Scripts/python.exe",
    ] {
        let candidate = repository_root.join(relative_path);
        if candidate.is_file() {
            return Ok(candidate);
        }
    }
    Err(
        "backend Python environment is missing; run `cd backend && uv sync` before Rust cross-language gates"
            .to_owned(),
    )
}

fn run_ci(repository_root: &Path) -> TaskResult<()> {
    verify_rules(repository_root)?;
    run_fmt(repository_root)?;
    run_check(repository_root)?;
    run_tests(repository_root)?;
    println!("ci: PASS");
    Ok(())
}

fn run_doctor(repository_root: &Path) -> TaskResult<()> {
    for (program, arguments) in [
        ("rustc", &["--version"][..]),
        ("cargo", &["--version"][..]),
        ("rustfmt", &["--version"][..]),
        ("cargo", &["clippy", "-V"][..]),
    ] {
        run_command(repository_root, program, arguments)?;
    }
    println!("doctor: PASS — mandatory Rust toolchain commands are available");
    Ok(())
}

fn run_deps(repository_root: &Path) -> TaskResult<()> {
    let deny_config = repository_root.join("native/deny.toml");
    if !deny_config.is_file() {
        return Err(
            "deps: BLOCKED — native/deny.toml is not configured; dependency audit is NOT RUN"
                .to_owned(),
        );
    }
    run_command(
        repository_root,
        "cargo",
        &["deny", "check", "--manifest-path", "native/Cargo.toml"],
    )?;
    println!("deps: PASS");
    Ok(())
}

fn run_command(repository_root: &Path, program: &str, arguments: &[&str]) -> TaskResult<()> {
    run_command_with_environment(repository_root, program, arguments, &[])
}

fn run_command_with_environment(
    current_directory: &Path,
    program: &str,
    arguments: &[&str],
    environment: &[(&str, String)],
) -> TaskResult<()> {
    let mut command = Command::new(program);
    command.args(arguments).current_dir(current_directory);
    for (key, value) in environment {
        command.env(key, value);
    }
    let status = command
        .status()
        .map_err(|error| format!("failed to execute {program}: {error}"))?;
    if !status.success() {
        return Err(format!(
            "command failed with status {status}: {program} {}",
            arguments.join(" ")
        ));
    }
    Ok(())
}
