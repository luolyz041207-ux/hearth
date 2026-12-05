"""Build the small native Android account preview using only the Android SDK and JDK."""

import argparse
import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZipFile

NAMESPACE = "app.hearth.account"
VERSION = "0.1.1"
ANDROID = "http://schemas.android.com/apk/res/android"
SUFFIX = ".exe" if os.name == "nt" else ""


def tool(root, name):
    path = root / (name + SUFFIX)
    if not path.is_file():
        raise SystemExit(f"Build tool not found: {path}")
    return str(path.resolve())


def run(*args):
    subprocess.run([str(arg) for arg in args], check=True)


def build(sdk, jdk, out, *, release):
    bin_dir = sdk / "build-tools" / "36.0.0"
    jar = sdk / "platforms" / "android-36" / "android.jar"
    java, javac = tool(jdk / "bin", "java"), tool(jdk / "bin", "javac")
    aapt2, align = tool(bin_dir, "aapt2"), tool(bin_dir, "zipalign")
    if not jar.is_file():
        raise SystemExit(f"Android platform not found: {jar}")
    sources = Path(__file__).resolve().parent / "app" / "src"
    manifest_package = NAMESPACE if release else NAMESPACE + ".preview"
    with tempfile.TemporaryDirectory(prefix="hearth-apk-", dir=out) as tmp:
        work = Path(tmp)
        res = work / "res"
        shutil.copytree(sources / "main" / "res", res)
        if not release:
            shutil.copytree(sources / "debug" / "res", res, dirs_exist_ok=True)
        manifest = ET.parse(sources / "main" / "AndroidManifest.xml")
        app = manifest.find("application")
        app.find("activity").set(f"{{{ANDROID}}}name", NAMESPACE + ".AccountActivity")
        manifest.getroot().set("package", manifest_package)
        if not release:
            app.set(f"{{{ANDROID}}}debuggable", "true")
            app.set(f"{{{ANDROID}}}label", "Hearth Preview")
        ET.register_namespace("android", ANDROID)
        manifest.write(work / "AndroidManifest.xml", encoding="utf-8", xml_declaration=True)
        compiled_res = work / "resources.zip"
        run(aapt2, "compile", "--dir", res, "-o", compiled_res)
        unaligned = work / "unaligned.apk"
        generated = work / "generated"
        generated.mkdir()
        run(aapt2, "link", "-I", jar, "--manifest", work / "AndroidManifest.xml", "--java", generated,
            "--custom-package", NAMESPACE, "--min-sdk-version", 26, "--target-sdk-version", 36,
            "--version-code", 1, "--version-name", VERSION, "-o", unaligned, compiled_res)
        build_config = generated / "BuildConfig.java"
        build_config.write_text(f"package {NAMESPACE};\npublic final class BuildConfig {{ "
                                f"public static final boolean DEBUG = {str(not release).lower()}; }}\n", encoding="ascii")
        classes = work / "classes"
        classes.mkdir()
        run(javac, "--release", 8, "-encoding", "UTF-8", "-classpath", jar, "-d", classes,
            *sorted(generated.rglob("*.java")), *sorted((sources / "main" / "java").rglob("*.java")))
        program = work / "classes.jar"
        with ZipFile(program, "w") as bundle:
            for clazz in sorted(classes.rglob("*.class")):
                bundle.write(clazz, clazz.relative_to(classes).as_posix())
        run(java, "-cp", bin_dir / "lib" / "d8.jar", "com.android.tools.r8.D8",
            "--release" if release else "--debug", "--min-api", 26, "--lib", jar, "--output", work, program)
        with ZipFile(unaligned, "a") as apk:
            apk.write(work / "classes.dex", "classes.dex")
        aligned = work / "aligned.apk"
        run(align, "-f", 4, unaligned, aligned)
        if release:
            target = out / f"Hearth-Android-{VERSION}-unsigned.apk"
            shutil.copyfile(aligned, target)
        else:
            # Ephemeral QA signing only. No release signing key is created or copied.
            keystore = work / "preview.p12"
            run(tool(jdk / "bin", "keytool"), "-genkeypair", "-keystore", keystore, "-storetype", "PKCS12",
                "-alias", "hearth-preview", "-keyalg", "RSA", "-keysize", 2048, "-validity", 365,
                "-dname", "CN=Hearth Local Preview", "-storepass", "android", "-keypass", "android")
            target = out / f"Hearth-Android-{VERSION}-preview.apk"
            signer = bin_dir / "lib" / "apksigner.jar"
            run(java, "-jar", signer, "sign", "--in", aligned, "--out", target, "--ks", keystore,
                "--ks-pass", "pass:android", "--ks-key-alias", "hearth-preview", "--v4-signing-enabled", "false")
            run(java, "-jar", signer, "verify", target)
    print(target, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk", type=Path, default=os.environ.get("ANDROID_HOME"))
    parser.add_argument("--jdk", type=Path, default=os.environ.get("JAVA_HOME"))
    parser.add_argument("--out", required=True, type=Path, help="existing artifact output directory")
    parser.add_argument("--release", action="store_true", help="make an unsigned HTTPS-only release APK")
    args = parser.parse_args()
    if not args.sdk or not args.jdk:
        parser.error("provide --sdk and --jdk or set ANDROID_HOME and JAVA_HOME")
    if not args.out.is_dir():
        parser.error("create the output directory first")
    build(args.sdk.resolve(), args.jdk.resolve(), args.out.resolve(), release=args.release)


if __name__ == "__main__":
    main()
