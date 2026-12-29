#!/usr/bin/env python3
"""Generate a minimal, reproducible Xcode project for the native client.

This script generates ``NodeClient.xcodeproj`` deterministically from the Swift
sources under ``App/Sources`` and the local Swift package ``NodeClientCore``.

Targets:
  * NodeClient     — iOS 17+ SwiftUI app (iphonesimulator/iphoneos)
  * NodeClientMac  — macOS 14+ SwiftUI app using the same sources/core, for
                     local verification against a dev stack

Both targets link the local Swift package product ``NodeClientCore`` (the
same library tested by ``swift test`` in ``NodeClientCore/``).
"""

from __future__ import annotations

import hashlib
import shutil
import sys
from pathlib import Path

IOS_ROOT = Path(__file__).resolve().parents[1]
PROJECT_DIR = IOS_ROOT / "NodeClient.xcodeproj"
SOURCES_ROOT = IOS_ROOT / "App" / "Sources"

TARGETS = [
    {
        "name": "NodeClient",
        "platform": "iOS",
        "product_type": "com.apple.product-type.application",
        "bundle_id": "com.agentconsistency.nodeclient",
        "info_plist": "App/Info-iOS.plist",
        "product_name": "NodeClient",
    },
    {
        "name": "NodeClientMac",
        "platform": "macOS",
        "product_type": "com.apple.product-type.application",
        "bundle_id": "com.agentconsistency.nodeclient.mac",
        "info_plist": "App/Info-macOS.plist",
        "product_name": "NodeClientMac",
    },
]


def oid(key: str) -> str:
    """Deterministic 24-hex-character Xcode object identifier."""
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:24].upper()


def quote(value: str) -> str:
    safe = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_./")
    if value and all(char in safe for char in value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main() -> int:
    if not SOURCES_ROOT.is_dir():
        print(f"error: sources directory not found: {SOURCES_ROOT}", file=sys.stderr)
        return 1

    swift_files = sorted(
        path.relative_to(IOS_ROOT).as_posix()
        for path in SOURCES_ROOT.rglob("*.swift")
        if path.is_file()
    )
    if not swift_files:
        print("error: no Swift sources found under App/Sources", file=sys.stderr)
        return 1

    info_plists = ["App/Info-iOS.plist", "App/Info-macOS.plist"]

    # --- stable IDs -------------------------------------------------------
    project_id = oid("project")
    main_group_id = oid("group:main")
    sources_group_id = oid("group:sources")
    plists_group_id = oid("group:plists")
    products_group_id = oid("group:products")
    project_config_list_id = oid("configlist:project")
    project_debug_id = oid("config:project:debug")
    project_release_id = oid("config:project:release")
    package_ref_id = oid("package:NodeClientCore")

    target_ids = {target["name"]: oid(f"target:{target['name']}") for target in TARGETS}
    target_config_lists = {name: oid(f"configlist:{name}") for name in target_ids}
    target_debug_configs = {name: oid(f"config:{name}:debug") for name in target_ids}
    target_release_configs = {name: oid(f"config:{name}:release") for name in target_ids}
    product_refs = {
        target["name"]: oid(f"product:{target['product_name']}.app") for target in TARGETS
    }
    sources_phases = {name: oid(f"phase:sources:{name}") for name in target_ids}
    frameworks_phases = {name: oid(f"phase:frameworks:{name}") for name in target_ids}
    resources_phases = {name: oid(f"phase:resources:{name}") for name in target_ids}
    package_product_ids = {name: oid(f"pkgproduct:{name}:NodeClientCore") for name in target_ids}
    package_build_ids = {name: oid(f"pkgbuild:{name}:NodeClientCore") for name in target_ids}

    file_refs = {path: oid(f"fileref:{path}") for path in swift_files + info_plists}
    build_files: dict[str, dict[str, str]] = {
        target["name"]: {path: oid(f"build:{target['name']}:{path}") for path in swift_files}
        for target in TARGETS
    }

    lines: list[str] = []
    add = lines.append

    add("// !$*UTF8*$!")
    add("{")
    add("\tarchiveVersion = 1;")
    add("\tclasses = {")
    add("\t};")
    add("\tobjectVersion = 60;")
    add("\tobjects = {")
    add("")

    # PBXBuildFile ---------------------------------------------------------
    add("/* Begin PBXBuildFile section */")
    for target in TARGETS:
        name = target["name"]
        for path in swift_files:
            add(
                f"\t\t{build_files[name][path]} /* {Path(path).name} in Sources */ = "
                f"{{isa = PBXBuildFile; fileRef = {file_refs[path]} /* {Path(path).name} */; }};"
            )
        add(
            f"\t\t{package_build_ids[name]} /* NodeClientCore in Frameworks */ = "
            f"{{isa = PBXBuildFile; productRef = {package_product_ids[name]} /* NodeClientCore */; }};"
        )
    add("/* End PBXBuildFile section */")
    add("")

    # PBXFileReference -----------------------------------------------------
    add("/* Begin PBXFileReference section */")
    for path in swift_files:
        add(
            f"\t\t{file_refs[path]} /* {Path(path).name} */ = {{isa = PBXFileReference; "
            f"lastKnownFileType = sourcecode.swift; path = {quote(path)}; sourceTree = \"<group>\"; }};"
        )
    for path in info_plists:
        add(
            f"\t\t{file_refs[path]} /* {Path(path).name} */ = {{isa = PBXFileReference; "
            f"lastKnownFileType = text.plist.xml; path = {quote(path)}; sourceTree = \"<group>\"; }};"
        )
    for target in TARGETS:
        name = target["name"]
        add(
            f"\t\t{product_refs[name]} /* {target['product_name']}.app */ = {{isa = PBXFileReference; "
            f"explicitFileType = wrapper.application; includeInIndex = 0; path = {target['product_name']}.app; "
            f"sourceTree = BUILT_PRODUCTS_DIR; }};"
        )
    add("/* End PBXFileReference section */")
    add("")

    # PBXFrameworksBuildPhase ---------------------------------------------
    add("/* Begin PBXFrameworksBuildPhase section */")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t{frameworks_phases[name]} /* Frameworks */ = {{")
        add("\t\t\tisa = PBXFrameworksBuildPhase;")
        add("\t\t\tbuildActionMask = 2147483647;")
        add("\t\t\tfiles = (")
        add(
            f"\t\t\t\t{package_build_ids[name]} /* NodeClientCore in Frameworks */,"
        )
        add("\t\t\t);")
        add("\t\t\trunOnlyForDeploymentPostprocessing = 0;")
        add("\t\t};")
    add("/* End PBXFrameworksBuildPhase section */")
    add("")

    # PBXGroup -------------------------------------------------------------
    add("/* Begin PBXGroup section */")
    add(f"\t\t{main_group_id} = {{")
    add("\t\t\tisa = PBXGroup;")
    add("\t\t\tchildren = (")
    add(f"\t\t\t\t{sources_group_id} /* App Sources */,")
    add(f"\t\t\t\t{plists_group_id} /* Info Plists */,")
    add(f"\t\t\t\t{products_group_id} /* Products */,")
    add("\t\t\t);")
    add("\t\t\tsourceTree = \"<group>\";")
    add("\t\t};")
    add(f"\t\t{sources_group_id} /* App Sources */ = {{")
    add("\t\t\tisa = PBXGroup;")
    add("\t\t\tchildren = (")
    for path in swift_files:
        add(f"\t\t\t\t{file_refs[path]} /* {Path(path).name} */,")
    add("\t\t\t);")
    add("\t\t\tname = \"App Sources\";")
    add("\t\t\tsourceTree = \"<group>\";")
    add("\t\t};")
    add(f"\t\t{plists_group_id} /* Info Plists */ = {{")
    add("\t\t\tisa = PBXGroup;")
    add("\t\t\tchildren = (")
    for path in info_plists:
        add(f"\t\t\t\t{file_refs[path]} /* {Path(path).name} */,")
    add("\t\t\t);")
    add("\t\t\tname = \"Info Plists\";")
    add("\t\t\tsourceTree = \"<group>\";")
    add("\t\t};")
    add(f"\t\t{products_group_id} /* Products */ = {{")
    add("\t\t\tisa = PBXGroup;")
    add("\t\t\tchildren = (")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t\t\t{product_refs[name]} /* {target['product_name']}.app */,")
    add("\t\t\t);")
    add("\t\t\tname = Products;")
    add("\t\t\tsourceTree = \"<group>\";")
    add("\t\t};")
    add("/* End PBXGroup section */")
    add("")

    # PBXNativeTarget ------------------------------------------------------
    add("/* Begin PBXNativeTarget section */")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t{target_ids[name]} /* {name} */ = {{")
        add("\t\t\tisa = PBXNativeTarget;")
        add(f"\t\t\tbuildConfigurationList = {target_config_lists[name]} /* Build configuration list for PBXNativeTarget \"{name}\" */;")
        add("\t\t\tbuildPhases = (")
        add(f"\t\t\t\t{sources_phases[name]} /* Sources */,")
        add(f"\t\t\t\t{frameworks_phases[name]} /* Frameworks */,")
        add(f"\t\t\t\t{resources_phases[name]} /* Resources */,")
        add("\t\t\t);")
        add("\t\t\tbuildRules = (")
        add("\t\t\t);")
        add("\t\t\tdependencies = (")
        add("\t\t\t);")
        add(f"\t\t\tname = {name};")
        add(f"\t\t\tpackageProductDependencies = (")
        add(f"\t\t\t\t{package_product_ids[name]} /* NodeClientCore */,")
        add("\t\t\t);")
        add(f"\t\t\tproductName = {name};")
        add(f"\t\t\tproductReference = {product_refs[name]} /* {target['product_name']}.app */;")
        add(f"\t\t\tproductType = \"{target['product_type']}\";")
        add("\t\t};")
    add("/* End PBXNativeTarget section */")
    add("")

    # PBXProject -----------------------------------------------------------
    add("/* Begin PBXProject section */")
    add(f"\t\t{project_id} /* Project object */ = {{")
    add("\t\t\tisa = PBXProject;")
    add("\t\t\tattributes = {")
    add("\t\t\t\tBuildIndependentTargetsInParallel = 1;")
    add("\t\t\t\tLastSwiftUpdateCheck = 1620;")
    add("\t\t\t\tLastUpgradeCheck = 1620;")
    add("\t\t\t\tTargetAttributes = {")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t\t\t\t{target_ids[name]} = {{")
        add("\t\t\t\t\t\tCreatedOnToolsVersion = 16.2;")
        add("\t\t\t\t\t};")
    add("\t\t\t\t};")
    add("\t\t\t};")
    add(f"\t\t\tbuildConfigurationList = {project_config_list_id} /* Build configuration list for PBXProject \"NodeClient\" */;")
    add("\t\t\tcompatibilityVersion = \"Xcode 15.0\";")
    add("\t\t\tdevelopmentRegion = en;")
    add("\t\t\thasScannedForEncodings = 0;")
    add("\t\t\tknownRegions = (")
    add("\t\t\t\ten,")
    add("\t\t\t\tBase,")
    add("\t\t\t);")
    add(f"\t\t\tmainGroup = {main_group_id};")
    add("\t\t\tpackageReferences = (")
    add(f"\t\t\t\t{package_ref_id} /* XCLocalSwiftPackageReference \"NodeClientCore\" */,")
    add("\t\t\t);")
    add(f"\t\t\tproductRefGroup = {products_group_id} /* Products */;")
    add("\t\t\tprojectDirPath = \"\";")
    add("\t\t\tprojectRoot = \"\";")
    add("\t\t\ttargets = (")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t\t\t{target_ids[name]} /* {name} */,")
    add("\t\t\t);")
    add("\t\t};")
    add("/* End PBXProject section */")
    add("")

    # PBXResourcesBuildPhase ----------------------------------------------
    add("/* Begin PBXResourcesBuildPhase section */")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t{resources_phases[name]} /* Resources */ = {{")
        add("\t\t\tisa = PBXResourcesBuildPhase;")
        add("\t\t\tbuildActionMask = 2147483647;")
        add("\t\t\tfiles = (")
        add("\t\t\t);")
        add("\t\t\trunOnlyForDeploymentPostprocessing = 0;")
        add("\t\t};")
    add("/* End PBXResourcesBuildPhase section */")
    add("")

    # PBXSourcesBuildPhase -------------------------------------------------
    add("/* Begin PBXSourcesBuildPhase section */")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t{sources_phases[name]} /* Sources */ = {{")
        add("\t\t\tisa = PBXSourcesBuildPhase;")
        add("\t\t\tbuildActionMask = 2147483647;")
        add("\t\t\tfiles = (")
        for path in swift_files:
            add(f"\t\t\t\t{build_files[name][path]} /* {Path(path).name} in Sources */,")
        add("\t\t\t);")
        add("\t\t\trunOnlyForDeploymentPostprocessing = 0;")
        add("\t\t};")
    add("/* End PBXSourcesBuildPhase section */")
    add("")

    # XCBuildConfiguration -------------------------------------------------
    add("/* Begin XCBuildConfiguration section */")
    add(f"\t\t{project_debug_id} /* Debug */ = {{")
    add("\t\t\tisa = XCBuildConfiguration;")
    add("\t\t\tbuildSettings = {")
    project_common = [
        "ALWAYS_SEARCH_USER_PATHS = NO;",
        "CLANG_ENABLE_MODULES = YES;",
        "CLANG_ENABLE_OBJC_ARC = YES;",
        "COPY_PHASE_STRIP = NO;",
        "ENABLE_STRICT_OBJC_MSGSEND = YES;",
        "ENABLE_USER_SCRIPT_SANDBOXING = YES;",
        "GCC_C_LANGUAGE_STANDARD = gnu17;",
        "GCC_NO_COMMON_BLOCKS = YES;",
        "SWIFT_VERSION = 6.0;",
    ]
    for line in project_common:
        add(f"\t\t\t\t{line}")
    for line in [
        "DEBUG_INFORMATION_FORMAT = dwarf;",
        "ENABLE_TESTABILITY = YES;",
        "GCC_DYNAMIC_NO_PIC = NO;",
        "GCC_OPTIMIZATION_LEVEL = 0;",
        "GCC_PREPROCESSOR_DEFINITIONS = (",
        "    \"DEBUG=1\",",
        "    \"$(inherited)\",",
        ");",
        "ONLY_ACTIVE_ARCH = YES;",
        "SWIFT_ACTIVE_COMPILATION_CONDITIONS = \"DEBUG $(inherited)\";",
        "SWIFT_OPTIMIZATION_LEVEL = \"-Onone\";",
    ]:
        add(f"\t\t\t\t{line}")
    add("\t\t\t};")
    add("\t\t\tname = Debug;")
    add("\t\t};")
    add(f"\t\t{project_release_id} /* Release */ = {{")
    add("\t\t\tisa = XCBuildConfiguration;")
    add("\t\t\tbuildSettings = {")
    for line in project_common:
        add(f"\t\t\t\t{line}")
    for line in [
        "DEBUG_INFORMATION_FORMAT = \"dwarf-with-dsym\";",
        "ENABLE_NS_ASSERTIONS = NO;",
        "SWIFT_COMPILATION_MODE = wholemodule;",
        "SWIFT_OPTIMIZATION_LEVEL = \"-O\";",
        "VALIDATE_PRODUCT = YES;",
    ]:
        add(f"\t\t\t\t{line}")
    add("\t\t\t};")
    add("\t\t\tname = Release;")
    add("\t\t};")

    for target in TARGETS:
        name = target["name"]
        for config, config_id in (("Debug", target_debug_configs[name]), ("Release", target_release_configs[name])):
            add(f"\t\t{config_id} /* {config} */ = {{")
            add("\t\t\tisa = XCBuildConfiguration;")
            add("\t\t\tbuildSettings = {")
            if target["platform"] == "iOS":
                settings = [
                    "CODE_SIGN_STYLE = Automatic;",
                    "CURRENT_PROJECT_VERSION = 1;",
                    "DEVELOPMENT_TEAM = \"\";",
                    "ENABLE_PREVIEWS = YES;",
                    "GENERATE_INFOPLIST_FILE = NO;",
                    f"INFOPLIST_FILE = {target['info_plist']};",
                    "IPHONEOS_DEPLOYMENT_TARGET = 17.0;",
                    "LD_RUNPATH_SEARCH_PATHS = (",
                    "    \"$(inherited)\",",
                    "    \"@executable_path/Frameworks\",",
                    ");",
                    "MARKETING_VERSION = 0.1.0;",
                    f"PRODUCT_BUNDLE_IDENTIFIER = {target['bundle_id']};",
                    "PRODUCT_NAME = \"$(TARGET_NAME)\";",
                    "SDKROOT = iphoneos;",
                    "SUPPORTED_PLATFORMS = \"iphoneos iphonesimulator\";",
                    "SUPPORTS_MACCATALYST = NO;",
                    "SWIFT_EMIT_LOC_STRINGS = YES;",
                    "TARGETED_DEVICE_FAMILY = \"1,2\";",
                ]
            else:
                settings = [
                    "CODE_SIGN_IDENTITY = \"-\";",
                    "CODE_SIGN_STYLE = Automatic;",
                    "COMBINE_HIDPI_IMAGES = YES;",
                    "CURRENT_PROJECT_VERSION = 1;",
                    "DEVELOPMENT_TEAM = \"\";",
                    "ENABLE_HARDENED_RUNTIME = NO;",
                    "ENABLE_PREVIEWS = YES;",
                    "GENERATE_INFOPLIST_FILE = NO;",
                    f"INFOPLIST_FILE = {target['info_plist']};",
                    "LD_RUNPATH_SEARCH_PATHS = (",
                    "    \"$(inherited)\",",
                    "    \"@executable_path/../Frameworks\",",
                    ");",
                    "MACOSX_DEPLOYMENT_TARGET = 14.0;",
                    "MARKETING_VERSION = 0.1.0;",
                    f"PRODUCT_BUNDLE_IDENTIFIER = {target['bundle_id']};",
                    "PRODUCT_NAME = \"$(TARGET_NAME)\";",
                    "SDKROOT = macosx;",
                ]
            for line in settings:
                add(f"\t\t\t\t{line}")
            add("\t\t\t};")
            add(f"\t\t\tname = {config};")
            add("\t\t};")
    add("/* End XCBuildConfiguration section */")
    add("")

    # XCConfigurationList --------------------------------------------------
    add("/* Begin XCConfigurationList section */")
    add(f"\t\t{project_config_list_id} /* Build configuration list for PBXProject \"NodeClient\" */ = {{")
    add("\t\t\tisa = XCConfigurationList;")
    add("\t\t\tbuildConfigurations = (")
    add(f"\t\t\t\t{project_debug_id} /* Debug */,")
    add(f"\t\t\t\t{project_release_id} /* Release */,")
    add("\t\t\t);")
    add("\t\t\tdefaultConfigurationIsVisible = 0;")
    add("\t\t\tdefaultConfigurationName = Release;")
    add("\t\t};")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t{target_config_lists[name]} /* Build configuration list for PBXNativeTarget \"{name}\" */ = {{")
        add("\t\t\tisa = XCConfigurationList;")
        add("\t\t\tbuildConfigurations = (")
        add(f"\t\t\t\t{target_debug_configs[name]} /* Debug */,")
        add(f"\t\t\t\t{target_release_configs[name]} /* Release */,")
        add("\t\t\t);")
        add("\t\t\tdefaultConfigurationIsVisible = 0;")
        add("\t\t\tdefaultConfigurationName = Release;")
        add("\t\t};")
    add("/* End XCConfigurationList section */")
    add("")

    # XCLocalSwiftPackageReference ----------------------------------------
    add("/* Begin XCLocalSwiftPackageReference section */")
    add(f"\t\t{package_ref_id} /* XCLocalSwiftPackageReference \"NodeClientCore\" */ = {{")
    add("\t\t\tisa = XCLocalSwiftPackageReference;")
    add("\t\t\trelativePath = NodeClientCore;")
    add("\t\t};")
    add("/* End XCLocalSwiftPackageReference section */")
    add("")

    # XCSwiftPackageProductDependency -------------------------------------
    add("/* Begin XCSwiftPackageProductDependency section */")
    for target in TARGETS:
        name = target["name"]
        add(f"\t\t{package_product_ids[name]} /* NodeClientCore */ = {{")
        add("\t\t\tisa = XCSwiftPackageProductDependency;")
        add(f"\t\t\tpackage = {package_ref_id} /* XCLocalSwiftPackageReference \"NodeClientCore\" */;")
        add("\t\t\tproductName = NodeClientCore;")
        add("\t\t};")
    add("/* End XCSwiftPackageProductDependency section */")
    add("\t};")
    add(f"\trootObject = {project_id} /* Project object */;")
    add("}")
    add("")

    if PROJECT_DIR.exists():
        shutil.rmtree(PROJECT_DIR)
    (PROJECT_DIR / "xcshareddata" / "xcschemes").mkdir(parents=True, exist_ok=True)
    (PROJECT_DIR / "project.xcworkspace").mkdir(parents=True, exist_ok=True)

    (PROJECT_DIR / "project.pbxproj").write_text("\n".join(lines), encoding="utf-8")

    (PROJECT_DIR / "project.xcworkspace" / "contents.xcworkspacedata").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Workspace version = "1.0">\n'
        '   <FileRef location = "self:"></FileRef>\n'
        '</Workspace>\n',
        encoding="utf-8",
    )

    for target in TARGETS:
        name = target["name"]
        scheme = f"""<?xml version="1.0" encoding="UTF-8"?>
<Scheme
   LastUpgradeVersion = "1620"
   version = "1.7">
   <BuildAction
      parallelizeBuildables = "YES"
      buildImplicitDependencies = "YES">
      <BuildActionEntries>
         <BuildActionEntry
            buildForTesting = "YES"
            buildForRunning = "YES"
            buildForProfiling = "YES"
            buildForArchiving = "YES"
            buildForAnalyzing = "YES">
            <BuildableReference
               BuildableIdentifier = "primary"
               BlueprintIdentifier = "{target_ids[name]}"
               BuildableName = "{target['product_name']}.app"
               BlueprintName = "{name}"
               ReferencedContainer = "container:NodeClient.xcodeproj">
            </BuildableReference>
         </BuildActionEntry>
      </BuildActionEntries>
   </BuildAction>
   <TestAction
      buildConfiguration = "Debug"
      selectedDebuggerIdentifier = "Xcode.DebuggerFoundation.Debugger.LLDB"
      selectedLauncherIdentifier = "Xcode.DebuggerFoundation.Launcher.LLDB"
      shouldUseLaunchSchemeArgsEnv = "YES">
      <Testables>
      </Testables>
   </TestAction>
   <LaunchAction
      buildConfiguration = "Debug"
      selectedDebuggerIdentifier = "Xcode.DebuggerFoundation.Debugger.LLDB"
      selectedLauncherIdentifier = "Xcode.DebuggerFoundation.Launcher.LLDB"
      launchStyle = "0"
      useCustomWorkingDirectory = "NO"
      ignoresPersistentStateOnLaunch = "NO"
      debugDocumentVersioning = "YES"
      debugServiceExtension = "internal"
      allowLocationSimulation = "YES">
      <BuildableProductRunnable
         runnableDebuggingMode = "0">
         <BuildableReference
            BuildableIdentifier = "primary"
            BlueprintIdentifier = "{target_ids[name]}"
            BuildableName = "{target['product_name']}.app"
            BlueprintName = "{name}"
            ReferencedContainer = "container:NodeClient.xcodeproj">
         </BuildableReference>
      </BuildableProductRunnable>
   </LaunchAction>
   <ProfileAction
      buildConfiguration = "Release"
      shouldUseLaunchSchemeArgsEnv = "YES"
      savedToolIdentifier = ""
      useCustomWorkingDirectory = "NO"
      debugDocumentVersioning = "YES">
      <BuildableProductRunnable
         runnableDebuggingMode = "0">
         <BuildableReference
            BuildableIdentifier = "primary"
            BlueprintIdentifier = "{target_ids[name]}"
            BuildableName = "{target['product_name']}.app"
            BlueprintName = "{name}"
            ReferencedContainer = "container:NodeClient.xcodeproj">
         </BuildableReference>
      </BuildableProductRunnable>
   </ProfileAction>
   <AnalyzeAction
      buildConfiguration = "Debug">
   </AnalyzeAction>
   <ArchiveAction
      buildConfiguration = "Release"
      revealArchiveInOrganizer = "YES">
   </ArchiveAction>
</Scheme>
"""
        (PROJECT_DIR / "xcshareddata" / "xcschemes" / f"{name}.xcscheme").write_text(scheme, encoding="utf-8")

    print(f"Generated {PROJECT_DIR.relative_to(IOS_ROOT)} ({len(swift_files)} Swift files, targets: {', '.join(target_ids)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
