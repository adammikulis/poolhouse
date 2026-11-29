//! Compile the real passive observer into the app; never starts an executable.
use std::collections::BTreeSet;
use std::env;
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Output};

pub(crate) fn untrusted_variable(key: &str) -> bool {
    key.starts_with("DYLD_") || key.starts_with("LD_") || key.starts_with("SWIFT_") || key.starts_with("CLANG_")
        || matches!(key, "TOOLCHAINS" | "DEVELOPER_DIR" | "SDKROOT" | "SWIFTFLAGS" | "CODESIGN_ALLOCATE" | "CPATH"
            | "C_INCLUDE_PATH" | "CPLUS_INCLUDE_PATH" | "OBJC_INCLUDE_PATH" | "LIBRARY_PATH"
            | "COMPILER_PATH" | "GCC_EXEC_PREFIX")
}

pub(crate) fn system_tool(program: &str, arguments: &[String]) -> Output {
    let mut command = Command::new(program);
    command.env("PATH", "/usr/bin:/bin:/usr/sbin:/sbin");
    for (name, _) in env::vars_os() {
        if untrusted_variable(&name.to_string_lossy()) { command.env_remove(name); }
    }
    let output = command.args(arguments).output().expect("could not run the installed developer tool");
    assert!(output.status.success(), "developer tool failed: {}", String::from_utf8_lossy(&output.stderr));
    output
}

pub(crate) fn trusted_component(path: &Path, owner: u32, group: u32, mode: u32, effective: u32) -> bool {
    let admin_applications = path == Path::new("/Applications") && owner == 0 && group == 80;
    (owner == 0 || owner == effective) && mode & 0o002 == 0 && (mode & 0o020 == 0 || admin_applications)
}

pub(crate) fn effective_uid() -> u32 {
    extern "C" { fn geteuid() -> u32; }
    unsafe { geteuid() }
}

fn trusted_components(path: &Path, boundary: &Path, effective: u32) {
    assert!(path.starts_with(boundary), "developer tool path is outside its trust boundary");
    for component in path.ancestors() {
        let metadata = fs::symlink_metadata(component).expect("developer tool path is unavailable");
        let mode = if metadata.file_type().is_symlink() { 0 } else { metadata.mode() };
        assert!(trusted_component(component, metadata.uid(), metadata.gid(), mode, effective),
                "developer tool path has an untrusted owner or permissions: {}", component.display());
        if component == boundary { break; }
    }
}

pub(crate) fn trusted_path_until(path: &Path, boundary: &Path, effective: u32) -> PathBuf {
    assert!(path.is_absolute() && !path.components().any(|p| matches!(p, std::path::Component::ParentDir)),
            "developer tool path must be absolute without parent traversal");
    trusted_components(path, boundary, effective);
    let canonical = path.canonicalize().expect("developer tool path is unavailable");
    let boundary = boundary.canonicalize().expect("developer tool trust boundary is unavailable");
    trusted_components(&canonical, &boundary, effective);
    canonical
}

fn trusted_path(path: &Path, effective: u32) -> PathBuf { trusted_path_until(path, Path::new("/"), effective) }

pub(crate) fn within_toolchain(path: &Path, toolchain: &Path) -> bool {
    path.starts_with("/usr/lib/swift") || path.starts_with(toolchain.join("lib/swift"))
}

fn toolchain(effective: u32) -> PathBuf {
    let selected = system_tool("/usr/bin/xcode-select", &["-p".into()]);
    let selected = std::str::from_utf8(&selected.stdout).expect("invalid developer directory").trim_end_matches('\n');
    assert!(!selected.contains(['\n', '\r', '\0']), "invalid developer directory");
    let selected = trusted_path(Path::new(selected), effective);
    let compiler = system_tool("/usr/bin/xcrun", &["--find".into(), "swiftc".into()]);
    let compiler = std::str::from_utf8(&compiler.stdout).expect("invalid Swift compiler path").trim_end_matches('\n');
    assert!(!compiler.contains(['\n', '\r', '\0']), "invalid Swift compiler path");
    let compiler = trusted_path(Path::new(compiler), effective);
    assert!(compiler.starts_with(&selected) && compiler.is_file(), "Swift compiler is outside the selected developer directory");
    let bin = compiler.parent().expect("Swift compiler has no bin directory");
    assert!(bin.file_name().is_some_and(|name| name == "bin"), "invalid Swift compiler directory");
    for name in ["libtool", "clang", "swift-driver"] {
        let helper = bin.join(name);
        if name == "libtool" || helper.exists() {
            let helper = trusted_path(&helper, effective);
            assert!(helper.starts_with(&selected) && helper.is_file(), "invalid Swift toolchain helper");
        }
    }
    let plugin_server = selected.join("Platforms/MacOSX.platform/Developer/usr/bin/swift-plugin-server");
    if plugin_server.exists() {
        let helper = trusted_path(&plugin_server, effective);
        assert!(helper.starts_with(&selected) && helper.is_file(), "invalid Swift plugin server");
    }
    bin.parent().expect("Swift compiler has no toolchain directory").to_path_buf()
}

fn runtime_directory(text: &str, root: &Path, effective: u32) -> PathBuf {
    assert!(!text.contains(['\n', '\r', '\0']), "invalid Swift runtime directory");
    let canonical = trusted_path(Path::new(text), effective);
    assert!(canonical.is_dir() && within_toolchain(&canonical, root), "Swift runtime directory is outside the selected toolchain");
    canonical
}

pub fn build() {
    let app = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").expect("missing app build root"));
    let output = PathBuf::from(env::var_os("OUT_DIR").expect("missing app build output"));
    let config: serde_json::Value = serde_json::from_slice(&fs::read(app.join("tauri.conf.json")).unwrap()).unwrap();
    let minimum = config["bundle"]["macOS"]["minimumSystemVersion"].as_str().expect("missing macOS deployment floor");
    assert!(minimum.chars().all(|c| c.is_ascii_digit() || c == '.') && minimum.chars().any(|c| c.is_ascii_digit()),
            "invalid macOS deployment floor");
    let architecture = match env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
        Ok("aarch64") => "arm64", Ok("x86_64") => "x86_64", _ => panic!("unsupported macOS app architecture"),
    };
    let target = format!("{architecture}-apple-macosx{minimum}");
    let effective = effective_uid();
    let root = toolchain(effective);
    let information: serde_json::Value = serde_json::from_slice(&system_tool("/usr/bin/swiftc", &[
        "-target".into(), target.clone(), "-print-target-info".into(),
    ]).stdout).expect("invalid Swift target metadata");
    let mut runtime_paths = BTreeSet::new();
    for path in information["paths"]["runtimeLibraryPaths"].as_array().expect("missing Swift runtime paths") {
        runtime_paths.insert(runtime_directory(path.as_str().expect("invalid Swift runtime path"), &root, effective));
    }
    let source = app.join("../native-service");
    let header = source.join("generated/PassiveServiceData.h");
    let files = [source.join("Inspection.swift"), source.join("Bridge.swift"),
                 source.join("generated/PassiveServiceData.swift")];
    let mut arguments = vec!["-j".into(), "1".into(), "-parse-as-library".into(), "-emit-library".into(),
        "-static".into(), "-module-name".into(), "PoolhousePassiveService".into(),
        "-target".into(), target, "-module-cache-path".into(), output.join("swift-modules").display().to_string(),
        "-import-objc-header".into(), header.display().to_string()];
    arguments.extend(files.iter().map(|p| p.display().to_string()));
    arguments.extend(["-o".into(), output.join("libpoolhouse_passive_service.a").display().to_string()]);
    system_tool("/usr/bin/swiftc", &arguments);
    println!("cargo:rerun-if-changed={}", app.join("tauri.conf.json").display());
    for path in files.iter().chain(std::iter::once(&header)) {
        println!("cargo:rerun-if-changed={}", path.display());
    }
    println!("cargo:rustc-link-search=native={}", output.display());
    for path in &runtime_paths { println!("cargo:rustc-link-search=native={}", path.display()); }
    println!("cargo:rustc-link-lib=static=poolhouse_passive_service");
    for library in information["target"]["compatibilityLibraries"].as_array().expect("missing Swift compatibility metadata") {
        let name = library["libraryName"].as_str().expect("invalid Swift compatibility library");
        assert!(name.starts_with("swiftCompatibility") && name.chars().all(|c| c.is_ascii_alphanumeric()),
                "unsupported Swift compatibility library");
        let archive = runtime_paths.iter().map(|path| path.join(format!("lib{name}.a")))
            .find(|path| path.exists()).expect("Swift compatibility library is unavailable");
        let archive = trusted_path(&archive, effective);
        assert!(archive.is_file() && within_toolchain(&archive, &root), "invalid Swift compatibility library path");
        println!("cargo:rustc-link-lib=static={name}");
    }
    for framework in ["Foundation", "ServiceManagement"] {
        println!("cargo:rustc-link-lib=framework={framework}");
    }
    if information["target"]["librariesRequireRPath"].as_bool() == Some(true) {
        // System runtime only: never embed a developer-account/toolchain path in the app.
        println!("cargo:rustc-link-arg=-Wl,-rpath,/usr/lib/swift");
    }
}
