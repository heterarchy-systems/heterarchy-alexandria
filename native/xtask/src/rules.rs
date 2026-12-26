//! Workspace, dependency-direction and compute-authority rules.

use serde::Deserialize;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Component, Path, PathBuf};
use toml::Value;

use crate::TaskResult;

const MODEL_BUFFER_MEMBER: &str = "crates/heterarchy-alexandria-model-buffer";
pub(crate) const MODEL_BUFFER_PACKAGE: &str = "heterarchy-alexandria-model-buffer";
const EXPECTED_MEMBERS: [&str; 4] = [
    "crates/heterarchy-alexandria-core",
    "crates/heterarchy-alexandria-py",
    MODEL_BUFFER_MEMBER,
    "xtask",
];
const EXPECTED_FEATURES: [&str; 9] = [
    "document_analysis",
    "chunking",
    "link_extraction",
    "fingerprint",
    "graph_compute",
    "embedding_compute",
    "retrieval_kernel",
    "context_reindex_manifest",
    "compile_plan",
];
const FORBIDDEN_CORE_DEPENDENCIES: [&str; 8] = [
    "pyo3",
    "sqlx",
    "postgres",
    "tokio-postgres",
    "diesel",
    "redis",
    "reqwest",
    "ureq",
];
const FORBIDDEN_CORE_SOURCE_MARKERS: [&str; 7] = [
    "pyo3::",
    "std::fs",
    "std::net",
    "std::process::Command",
    "sqlx::",
    "redis::",
    "reqwest::",
];

#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Authority {
    Python,
    Rust,
}

#[derive(Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum RetirementState {
    Pending,
    Complete,
}

#[derive(Debug, Deserialize)]
struct LegacyPythonMarker {
    path: String,
    contains: String,
}

#[derive(Debug, Deserialize)]
struct FeatureAuthority {
    authority: Authority,
    python_retirement: RetirementState,
    legacy_inventory_complete: bool,
    golden_corpora: Vec<String>,
    legacy_python_markers: Vec<LegacyPythonMarker>,
    forbidden_python_imports_when_rust: Vec<String>,
}

#[derive(Debug, Deserialize)]
struct CutoverPolicy {
    forbidden_production_markers: Vec<String>,
}

#[derive(Debug, Deserialize)]
struct AuthorityRegistry {
    schema_version: u32,
    cutover: CutoverPolicy,
    features: BTreeMap<String, FeatureAuthority>,
}

pub(crate) fn verify_rules(repository_root: &Path) -> TaskResult<()> {
    let workspace_manifest = read_toml(&repository_root.join("native/Cargo.toml"))?;
    verify_workspace_manifest(&workspace_manifest)?;
    verify_member_manifests(repository_root)?;
    verify_dependency_direction(repository_root)?;
    verify_core_effect_boundary(repository_root)?;
    verify_authority_registry(repository_root)?;
    println!("rules: PASS");
    Ok(())
}

fn verify_workspace_manifest(manifest: &Value) -> TaskResult<()> {
    let workspace = manifest
        .get("workspace")
        .and_then(Value::as_table)
        .ok_or_else(|| "native/Cargo.toml is missing [workspace]".to_owned())?;

    let resolver = workspace
        .get("resolver")
        .and_then(Value::as_str)
        .ok_or_else(|| "workspace resolver is missing".to_owned())?;
    if resolver != "3" {
        return Err(format!("workspace resolver must be 3, found {resolver}"));
    }

    let package = workspace
        .get("package")
        .and_then(Value::as_table)
        .ok_or_else(|| "workspace is missing [workspace.package]".to_owned())?;
    let edition = package
        .get("edition")
        .and_then(Value::as_str)
        .ok_or_else(|| "workspace package edition is missing".to_owned())?;
    if edition != "2024" {
        return Err(format!("workspace edition must be 2024, found {edition}"));
    }

    verify_workspace_members(workspace)?;
    verify_workspace_lints(workspace)
}

fn verify_workspace_members(workspace: &toml::Table) -> TaskResult<()> {
    let members = workspace
        .get("members")
        .and_then(Value::as_array)
        .ok_or_else(|| "workspace members are missing".to_owned())?;
    let mut actual = BTreeSet::new();
    for member in members {
        let member = member
            .as_str()
            .ok_or_else(|| "workspace member must be a string".to_owned())?;
        actual.insert(member);
    }
    let expected = BTreeSet::from(EXPECTED_MEMBERS);
    if actual != expected {
        return Err(format!(
            "workspace members differ: expected {expected:?}, found {actual:?}"
        ));
    }
    Ok(())
}

fn verify_workspace_lints(workspace: &toml::Table) -> TaskResult<()> {
    let lints = workspace
        .get("lints")
        .and_then(Value::as_table)
        .ok_or_else(|| "workspace is missing [workspace.lints]".to_owned())?;
    let rust_lints = lints
        .get("rust")
        .and_then(Value::as_table)
        .ok_or_else(|| "workspace is missing [workspace.lints.rust]".to_owned())?;
    require_lint_level(rust_lints, "unsafe_code", "forbid")?;
    require_lint_level(rust_lints, "unused_must_use", "deny")?;

    let clippy_lints = lints
        .get("clippy")
        .and_then(Value::as_table)
        .ok_or_else(|| "workspace is missing [workspace.lints.clippy]".to_owned())?;
    require_lint_level(clippy_lints, "all", "deny")?;
    require_lint_level(clippy_lints, "pedantic", "warn")?;
    for lint in [
        "unwrap_used",
        "expect_used",
        "panic",
        "todo",
        "unimplemented",
        "dbg_macro",
    ] {
        require_lint_level(clippy_lints, lint, "deny")?;
    }
    if clippy_lints.contains_key("restriction") {
        return Err("whole clippy restriction group must not be configured".to_owned());
    }
    Ok(())
}

fn require_lint_level(table: &toml::Table, lint: &str, expected: &str) -> TaskResult<()> {
    let value = table
        .get(lint)
        .ok_or_else(|| format!("required lint {lint} is missing"))?;
    let level = if let Some(level) = value.as_str() {
        level
    } else {
        value
            .as_table()
            .and_then(|lint_table| lint_table.get("level"))
            .and_then(Value::as_str)
            .ok_or_else(|| format!("lint {lint} has no string level"))?
    };
    if level != expected {
        return Err(format!("lint {lint} must be {expected}, found {level}"));
    }
    Ok(())
}

fn verify_member_manifests(repository_root: &Path) -> TaskResult<()> {
    for member in EXPECTED_MEMBERS {
        let manifest_path = repository_root
            .join("native")
            .join(member)
            .join("Cargo.toml");
        let manifest = read_toml(&manifest_path)?;
        verify_workspace_inheritance(&manifest, member)?;
    }
    Ok(())
}

fn verify_workspace_inheritance(manifest: &Value, member: &str) -> TaskResult<()> {
    let package = manifest
        .get("package")
        .and_then(Value::as_table)
        .ok_or_else(|| format!("{member} is missing [package]"))?;
    for key in ["version", "edition", "rust-version", "license"] {
        let inherited = package
            .get(key)
            .and_then(Value::as_table)
            .and_then(|value| value.get("workspace"))
            .and_then(Value::as_bool)
            .unwrap_or(false);
        if !inherited {
            return Err(format!(
                "{member} must inherit package.{key} from the workspace"
            ));
        }
    }

    let inherits_lints = manifest
        .get("lints")
        .and_then(Value::as_table)
        .and_then(|lints| lints.get("workspace"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    if member == MODEL_BUFFER_MEMBER {
        if inherits_lints {
            return Err(
                "approved model buffer must declare its exact local lint boundary".to_owned(),
            );
        }
        return verify_model_buffer_manifest(manifest);
    }
    if !inherits_lints {
        return Err(format!("{member} must declare [lints] workspace = true"));
    }
    Ok(())
}

fn verify_model_buffer_manifest(manifest: &Value) -> TaskResult<()> {
    if manifest
        .get("package")
        .and_then(|p| p.get("name"))
        .and_then(Value::as_str)
        != Some(MODEL_BUFFER_PACKAGE)
    {
        return Err("unsafe approval is limited to the exact model buffer package".to_owned());
    }
    let lints = manifest
        .get("lints")
        .and_then(Value::as_table)
        .ok_or_else(|| "model buffer must declare local lints".to_owned())?;
    let rust_lints = lints
        .get("rust")
        .and_then(Value::as_table)
        .ok_or_else(|| "model buffer must declare Rust lints".to_owned())?;
    for (name, level) in [
        ("unsafe_code", "allow"),
        ("unsafe_op_in_unsafe_fn", "deny"),
        ("unused_must_use", "deny"),
        ("warnings", "deny"),
    ] {
        require_lint_level(rust_lints, name, level)?;
    }
    let clippy = lints
        .get("clippy")
        .and_then(Value::as_table)
        .ok_or_else(|| "model buffer must declare Clippy lints".to_owned())?;
    for (name, level) in [
        ("all", "deny"),
        ("pedantic", "warn"),
        ("dbg_macro", "deny"),
        ("expect_used", "deny"),
        ("panic", "deny"),
        ("todo", "deny"),
        ("unimplemented", "deny"),
        ("unwrap_used", "deny"),
    ] {
        require_lint_level(clippy, name, level)?;
    }
    let dependencies = dependency_table(manifest);
    if dependencies.len() != 1
        || dependencies
            .get("libc")
            .and_then(|dependency| dependency.get("workspace"))
            .and_then(Value::as_bool)
            != Some(true)
    {
        return Err("model buffer may only reuse workspace libc".to_owned());
    }
    for section in ["dev-dependencies", "build-dependencies", "target"] {
        if manifest.get(section).is_some() {
            return Err(format!(
                "model buffer has unreviewed dependency section {section}"
            ));
        }
    }
    Ok(())
}

fn verify_dependency_direction(repository_root: &Path) -> TaskResult<()> {
    let workspace_manifest = read_toml(&repository_root.join("native/Cargo.toml"))?;
    verify_pyo3_workspace_configuration(&workspace_manifest)?;

    let core_manifest =
        read_toml(&repository_root.join("native/crates/heterarchy-alexandria-core/Cargo.toml"))?;
    let adapter_manifest =
        read_toml(&repository_root.join("native/crates/heterarchy-alexandria-py/Cargo.toml"))?;

    let core_dependencies = dependency_table(&core_manifest);
    if core_dependencies.contains_key(MODEL_BUFFER_PACKAGE) {
        return Err("core must not depend on the platform model-buffer boundary".to_owned());
    }
    if core_dependencies.contains_key("pyo3") {
        return Err("core crate must not depend on PyO3".to_owned());
    }
    if core_dependencies.contains_key("heterarchy-alexandria-py") {
        return Err("core crate must not depend on the Python adapter".to_owned());
    }

    let adapter_dependencies = dependency_table(&adapter_manifest);
    let buffer_path = adapter_dependencies
        .get(MODEL_BUFFER_PACKAGE)
        .and_then(|dependency| dependency.get("path"))
        .and_then(Value::as_str);
    if buffer_path != Some("../heterarchy-alexandria-model-buffer") {
        return Err("adapter must use the approved local model-buffer boundary".to_owned());
    }
    let core_dependency = adapter_dependencies
        .get("heterarchy-alexandria-core")
        .ok_or_else(|| "Python adapter must depend on heterarchy-alexandria-core".to_owned())?;
    let core_path = core_dependency
        .as_table()
        .and_then(|dependency| dependency.get("path"))
        .and_then(Value::as_str)
        .ok_or_else(|| "adapter core dependency must be a local path dependency".to_owned())?;
    if core_path != "../heterarchy-alexandria-core" {
        return Err(format!(
            "unexpected adapter->core dependency path: {core_path}"
        ));
    }
    if !adapter_dependencies.contains_key("pyo3") {
        return Err("Python adapter must own the PyO3 dependency".to_owned());
    }

    let adapter_build_dependencies = adapter_manifest
        .get("build-dependencies")
        .and_then(Value::as_table)
        .ok_or_else(|| "Python adapter must declare [build-dependencies]".to_owned())?;
    if !adapter_build_dependencies.contains_key("pyo3-build-config") {
        return Err("Python adapter must own pyo3-build-config as a build dependency".to_owned());
    }

    let build_script = "native/crates/heterarchy-alexandria-py/build.rs";
    require_non_empty_file(repository_root, build_script)?;
    let build_script_source = read_file(&repository_root.join(build_script))?;
    if !build_script_source.contains("pyo3_build_config::add_extension_module_link_args()") {
        return Err(
            "Python adapter build.rs must call pyo3_build_config::add_extension_module_link_args()"
                .to_owned(),
        );
    }
    Ok(())
}

fn verify_pyo3_workspace_configuration(manifest: &Value) -> TaskResult<()> {
    let workspace_dependencies = manifest
        .get("workspace")
        .and_then(Value::as_table)
        .and_then(|workspace| workspace.get("dependencies"))
        .and_then(Value::as_table)
        .ok_or_else(|| "workspace is missing [workspace.dependencies]".to_owned())?;
    let pyo3 = workspace_dependencies
        .get("pyo3")
        .and_then(Value::as_table)
        .ok_or_else(|| "workspace dependency pyo3 must use a dependency table".to_owned())?;
    let features = pyo3
        .get("features")
        .and_then(Value::as_array)
        .ok_or_else(|| "workspace pyo3 dependency must declare explicit features".to_owned())?;
    let feature_names = features
        .iter()
        .filter_map(Value::as_str)
        .collect::<BTreeSet<_>>();
    if feature_names.contains("extension-module") {
        return Err(
            "PyO3 extension-module feature is forbidden: it breaks Rust test/doc-test linking on current PyO3; use the adapter build.rs linker hook"
                .to_owned(),
        );
    }
    if !feature_names.contains("macros") {
        return Err("workspace PyO3 dependency must enable the macros feature".to_owned());
    }
    if !workspace_dependencies.contains_key("pyo3-build-config") {
        return Err("workspace must declare pyo3-build-config".to_owned());
    }
    Ok(())
}

fn dependency_table(manifest: &Value) -> toml::Table {
    manifest
        .get("dependencies")
        .and_then(Value::as_table)
        .cloned()
        .unwrap_or_default()
}

fn verify_core_effect_boundary(repository_root: &Path) -> TaskResult<()> {
    let core_root = repository_root.join("native/crates/heterarchy-alexandria-core");
    let manifest = read_toml(&core_root.join("Cargo.toml"))?;
    for section in ["dependencies", "dev-dependencies", "build-dependencies"] {
        if let Some(dependencies) = manifest.get(section).and_then(Value::as_table) {
            for dependency in dependencies.keys() {
                if is_forbidden_core_dependency(dependency) {
                    return Err(format!(
                        "core crate has forbidden effect/Python dependency {dependency} in [{section}]"
                    ));
                }
            }
        }
    }

    for source_file in files_with_extension(&core_root.join("src"), "rs")? {
        let source = read_file(&source_file)?;
        for marker in FORBIDDEN_CORE_SOURCE_MARKERS {
            if source.contains(marker) {
                return Err(format!(
                    "core source {} contains forbidden effect marker {marker}",
                    source_file.display()
                ));
            }
        }
    }
    Ok(())
}

fn is_forbidden_core_dependency(dependency: &str) -> bool {
    FORBIDDEN_CORE_DEPENDENCIES.contains(&dependency) || dependency.starts_with("aws-sdk-")
}

fn verify_authority_registry(repository_root: &Path) -> TaskResult<()> {
    let registry_path = repository_root.join("native/feature_authority.toml");
    let registry_source = read_file(&registry_path)?;
    let registry: AuthorityRegistry = toml::from_str(&registry_source)
        .map_err(|error| format!("failed to parse {}: {error}", registry_path.display()))?;
    if registry.schema_version != 1 {
        return Err(format!(
            "feature authority schema_version must be 1, found {}",
            registry.schema_version
        ));
    }
    verify_feature_set(&registry)?;

    let mut rust_authority_exists = false;
    for (feature_name, feature) in &registry.features {
        verify_feature_authority(repository_root, feature_name, feature)?;
        rust_authority_exists |= feature.authority == Authority::Rust;
    }
    if rust_authority_exists {
        verify_no_permanent_fallbacks(repository_root, &registry.cutover)?;
    }
    Ok(())
}

fn verify_feature_set(registry: &AuthorityRegistry) -> TaskResult<()> {
    let actual = registry
        .features
        .keys()
        .map(String::as_str)
        .collect::<BTreeSet<_>>();
    let expected = BTreeSet::from(EXPECTED_FEATURES);
    if actual != expected {
        return Err(format!(
            "feature authority registry differs: expected {expected:?}, found {actual:?}"
        ));
    }
    Ok(())
}

fn verify_feature_authority(
    repository_root: &Path,
    feature_name: &str,
    feature: &FeatureAuthority,
) -> TaskResult<()> {
    validate_registry_paths(feature_name, feature)?;
    for corpus in &feature.golden_corpora {
        require_non_empty_file(repository_root, corpus)?;
    }
    match feature.authority {
        Authority::Python => {
            if feature.python_retirement == RetirementState::Complete {
                return Err(format!(
                    "{feature_name}: Python authority cannot declare Python retirement complete"
                ));
            }
        }
        Authority::Rust => {
            if feature.python_retirement != RetirementState::Complete {
                return Err(format!(
                    "{feature_name}: Rust authority requires python_retirement = complete"
                ));
            }
            if !feature.legacy_inventory_complete {
                return Err(format!(
                    "{feature_name}: Rust authority requires a completed live Python owner inventory"
                ));
            }
            if feature.golden_corpora.is_empty() {
                return Err(format!(
                    "{feature_name}: Rust authority requires at least one golden corpus"
                ));
            }
            verify_legacy_markers_removed(repository_root, feature_name, feature)?;
            verify_forbidden_python_imports_removed(repository_root, feature_name, feature)?;
        }
    }
    Ok(())
}

fn validate_registry_paths(feature_name: &str, feature: &FeatureAuthority) -> TaskResult<()> {
    for corpus in &feature.golden_corpora {
        validate_repository_relative_path(feature_name, corpus)?;
    }
    for marker in &feature.legacy_python_markers {
        validate_repository_relative_path(feature_name, &marker.path)?;
        if marker.contains.trim().is_empty() {
            return Err(format!("{feature_name}: legacy marker cannot be empty"));
        }
    }
    for import in &feature.forbidden_python_imports_when_rust {
        if import.trim().is_empty() {
            return Err(format!(
                "{feature_name}: forbidden Python import cannot be empty"
            ));
        }
    }
    Ok(())
}

fn validate_repository_relative_path(feature_name: &str, value: &str) -> TaskResult<()> {
    let path = Path::new(value);
    let escapes_repository = path.is_absolute()
        || path.components().any(|component| {
            matches!(
                component,
                Component::ParentDir | Component::RootDir | Component::Prefix(_)
            )
        });
    if value.trim().is_empty() || escapes_repository {
        return Err(format!(
            "{feature_name}: registry path must be a non-empty repository-relative path: {value}"
        ));
    }
    Ok(())
}

fn verify_legacy_markers_removed(
    repository_root: &Path,
    feature_name: &str,
    feature: &FeatureAuthority,
) -> TaskResult<()> {
    for marker in &feature.legacy_python_markers {
        let path = repository_root.join(&marker.path);
        if path.is_file() && read_file(&path)?.contains(&marker.contains) {
            return Err(format!(
                "{feature_name}: legacy Python authority marker remains at {}: {}",
                marker.path, marker.contains
            ));
        }
    }
    Ok(())
}

fn verify_forbidden_python_imports_removed(
    repository_root: &Path,
    feature_name: &str,
    feature: &FeatureAuthority,
) -> TaskResult<()> {
    let python_roots = [
        repository_root.join("backend/app"),
        repository_root.join("backend/tests"),
        repository_root.join("native/tests"),
    ];
    for forbidden_import in &feature.forbidden_python_imports_when_rust {
        for python_root in &python_roots {
            if let Some(path) = find_python_import_marker(python_root, forbidden_import)? {
                return Err(format!(
                    "{feature_name}: forbidden Python import marker {forbidden_import} remains in {}",
                    path.display()
                ));
            }
        }
    }
    Ok(())
}

fn verify_no_permanent_fallbacks(
    repository_root: &Path,
    cutover: &CutoverPolicy,
) -> TaskResult<()> {
    let production_root = repository_root.join("backend/app");
    for marker in &cutover.forbidden_production_markers {
        if marker.trim().is_empty() {
            return Err("cutover forbidden production marker cannot be empty".to_owned());
        }
        if let Some(path) = find_marker(&production_root, "py", marker)? {
            return Err(format!(
                "permanent Python/Rust fallback marker {marker} remains in {}",
                path.display()
            ));
        }
    }
    Ok(())
}

fn find_marker(root: &Path, extension: &str, marker: &str) -> TaskResult<Option<PathBuf>> {
    for path in files_with_extension(root, extension)? {
        if read_file(&path)?.contains(marker) {
            return Ok(Some(path));
        }
    }
    Ok(None)
}

fn find_python_import_marker(root: &Path, marker: &str) -> TaskResult<Option<PathBuf>> {
    for path in files_with_extension(root, "py")? {
        if contains_python_module_marker(&read_file(&path)?, marker) {
            return Ok(Some(path));
        }
    }
    Ok(None)
}

fn contains_python_module_marker(source: &str, marker: &str) -> bool {
    source.match_indices(marker).any(|(offset, matched)| {
        // A retired package marker also forbids its submodules, but does not
        // name unrelated modules such as fastembed_runtime or fastembed_tools.
        source[offset + matched.len()..]
            .chars()
            .next()
            .is_none_or(|next| next != '_' && !next.is_alphanumeric())
    })
}

fn files_with_extension(root: &Path, extension: &str) -> TaskResult<Vec<PathBuf>> {
    let mut files = Vec::new();
    collect_files_with_extension(root, extension, &mut files)?;
    files.sort();
    Ok(files)
}

fn collect_files_with_extension(
    root: &Path,
    extension: &str,
    files: &mut Vec<PathBuf>,
) -> TaskResult<()> {
    let entries = fs::read_dir(root)
        .map_err(|error| format!("failed to read directory {}: {error}", root.display()))?;
    for entry in entries {
        let entry = entry
            .map_err(|error| format!("failed to read entry in {}: {error}", root.display()))?;
        let path = entry.path();
        if path.is_dir() {
            collect_files_with_extension(&path, extension, files)?;
        } else if path.extension().and_then(|value| value.to_str()) == Some(extension) {
            files.push(path);
        }
    }
    Ok(())
}

pub(crate) fn require_non_empty_file(
    repository_root: &Path,
    relative_path: &str,
) -> TaskResult<()> {
    validate_repository_relative_path("rules", relative_path)?;
    let path = repository_root.join(relative_path);
    let contents = read_file(&path)?;
    if contents.trim().is_empty() {
        return Err(format!("required file is empty: {relative_path}"));
    }
    Ok(())
}

fn read_toml(path: &Path) -> TaskResult<Value> {
    let source = read_file(path)?;
    toml::from_str::<Value>(&source)
        .map_err(|error| format!("failed to parse {}: {error}", path.display()))
}

fn read_file(path: &Path) -> TaskResult<String> {
    fs::read_to_string(path).map_err(|error| format!("failed to read {}: {error}", path.display()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::repository_root;

    #[test]
    fn unsafe_exception_rejects_other_packages_and_weakened_lints() -> TaskResult<()> {
        let root = repository_root()?;
        let manifest = read_toml(
            &root
                .join("native")
                .join(MODEL_BUFFER_MEMBER)
                .join("Cargo.toml"),
        )?;
        verify_workspace_inheritance(&manifest, MODEL_BUFFER_MEMBER)?;
        assert!(
            verify_workspace_inheritance(&manifest, "crates/heterarchy-alexandria-core").is_err()
        );
        for (key, value) in [
            ("unsafe_code", "warn"),
            ("unsafe_op_in_unsafe_fn", "allow"),
            ("warnings", "warn"),
            ("unused_must_use", "allow"),
        ] {
            let mut changed = manifest.clone();
            changed["lints"]["rust"][key] = Value::String(value.to_owned());
            assert!(verify_model_buffer_manifest(&changed).is_err(), "{key}");
        }
        let mut changed = manifest.clone();
        changed["package"]["name"] = Value::String("unapproved-boundary".to_owned());
        assert!(verify_model_buffer_manifest(&changed).is_err());
        let mut changed = manifest;
        changed["dependencies"]["libc"]["workspace"] = Value::Boolean(false);
        assert!(verify_model_buffer_manifest(&changed).is_err());
        Ok(())
    }

    #[test]
    fn retired_import_markers_respect_module_identifier_boundaries() {
        for source in [
            "from fastembed import TextEmbedding",
            "from fastembed.text.embedding import TextEmbedding",
            "from fastembed",
        ] {
            assert!(contains_python_module_marker(source, "from fastembed"));
        }
        for source in [
            "from fastembed_runtime import bootstrap_cached_fastembed_runtime",
            "from fastembed2 import helper",
            "from fastembed도구 import helper",
        ] {
            assert!(!contains_python_module_marker(source, "from fastembed"));
        }
        assert!(contains_python_module_marker(
            "from app.retired_module.child import value",
            "app.retired_module"
        ));
        assert!(!contains_python_module_marker(
            "from app.retired_module_native import value",
            "app.retired_module"
        ));
    }
}
