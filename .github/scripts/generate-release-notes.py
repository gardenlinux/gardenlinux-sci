#!/usr/bin/env python3
"""Generate SCI release notes and package changes from published OCI images."""

import argparse
import json
import re
import subprocess
from pathlib import Path


COMPONENTS = (
    "containerd",
    "curl",
    "libc-bin",
    "linux-image-amd64",
    "openssh-server",
    "openssl",
    "runc",
    "systemd",
    "cloud-hypervisor-gl",
    "edk2-cloud-hypervisor-gl",
)
MANIFEST_MEDIA_TYPE = "application/io.gardenlinux.manifest"


def fetch_manifest(reference):
    result = subprocess.run(
        ["oras", "manifest", "fetch", reference],
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(result.stdout)


def checked_digest(descriptor):
    digest = descriptor.get("digest", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ValueError(f"Invalid OCI digest: {digest!r}")
    return digest


def select_image(index):
    """Select by features rather than the release-line-specific metal/baremetal name."""
    images = []
    for image in index.get("manifests", []):
        annotations = image.get("annotations", {})
        architecture = image.get("platform", {}).get("architecture")
        architecture = architecture or annotations.get("architecture")
        features = set(annotations.get("feature_set", "").split(","))
        # scidev inherits sci/_usi, but is not the release image.
        if architecture == "amd64" and {"sci", "_usi"} <= features and "scidev" not in features:
            images.append(image)
    if len(images) != 1:
        raise ValueError(f"Expected exactly one amd64 sci/_usi image, found {len(images)}")
    return checked_digest(images[0])


def fetch_image_packages(repository, digest, version, commit):
    image = fetch_manifest(f"{repository}@{digest}")
    annotations = image.get("annotations", {})
    if annotations.get("version") != version:
        raise ValueError("OCI image version does not match the release tag")
    if annotations.get("commit") != commit[:8]:
        raise ValueError("OCI image commit does not match the tagged commit")

    layers = [
        layer for layer in image.get("layers", [])
        if layer.get("mediaType") == MANIFEST_MEDIA_TYPE
    ]
    if len(layers) != 1:
        raise ValueError(f"Expected exactly one package manifest layer, found {len(layers)}")
    result = subprocess.run(
        ["oras", "blob", "fetch", "--output", "-", f"{repository}@{checked_digest(layers[0])}"],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout


def fetch_package_manifest(repository, version, commit):
    index = fetch_manifest(f"{repository}:{version}")
    return fetch_image_packages(repository, select_image(index), version, commit)


def fetch_release_manifests(repository, version, commit):
    """Fetch every image, without filtering architecture or feature set."""
    index = fetch_manifest(f"{repository}:{version}")
    images = index.get("manifests", [])
    if not images:
        raise ValueError(f"No images found for release {version}")
    manifests = {}
    for image in images:
        digest = checked_digest(image)
        if digest not in manifests:
            manifests[digest] = fetch_image_packages(repository, digest, version, commit)
    return index, manifests


def previous_release(version, commit):
    """Find the newest earlier tag on this release line reachable from the commit."""
    current = tuple(map(int, version.split(".")))
    result = subprocess.run(
        ["git", "tag", "--merged", commit], check=True, capture_output=True, text=True,
    )
    candidates = []
    for tag in result.stdout.splitlines():
        if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", tag):
            numbers = tuple(map(int, tag.split(".")))
            if numbers[0] == current[0] and numbers < current:
                candidates.append((numbers, tag))
    if not candidates:
        raise ValueError(f"No previous release tag found for {version}")
    return max(candidates)[1]


def package_versions(manifests):
    """Union package/version pairs, preserving dpkg architecture qualifiers."""
    packages = {}
    for manifest in manifests:
        for line in manifest.splitlines():
            if not line.strip():
                continue
            fields = line.split()
            if len(fields) != 2:
                raise ValueError(f"Invalid package manifest line: {line!r}")
            name, version = fields
            packages.setdefault(name, set()).add(version)
    return packages


def render_package_changes(previous_manifests, current_manifests, previous_version, version):
    previous = package_versions(previous_manifests)
    current = package_versions(current_manifests)
    lines = [f"| Package | {previous_version} | {version} |", "| --- | --- | --- |"]
    for name in sorted(previous.keys() | current.keys()):
        before, after = previous.get(name, set()), current.get(name, set())
        if before == after:
            continue
        # Only show differing package/version pairs, like diff of sorted unions.
        before, after = before - after, after - before
        old = "<br>".join(f"`{value}`" for value in sorted(before)) or "—"
        new = "<br>".join(f"`{value}`" for value in sorted(after)) or "—"
        lines.append(f"| {name} | {old} | {new} |")
    return "\n".join(lines) + "\n"


def parse_packages(manifest):
    packages = {}
    for line in manifest.splitlines():
        if not line.strip():
            continue
        fields = line.split()
        if len(fields) != 2:
            raise ValueError(f"Invalid package manifest line: {line!r}")
        name, version = fields
        # dpkg may include architecture qualifiers, e.g. libvirt0:amd64.
        name = name.split(":", 1)[0]
        if name in packages and packages[name] != version:
            raise ValueError(f"Conflicting versions for {name}")
        packages[name] = version
    return packages


def render_release_notes(manifest, version, package_changes=None):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError(f"Invalid release version: {version!r}")
    packages = parse_packages(manifest)
    missing = [name for name in COMPONENTS if name not in packages]
    if missing:
        raise ValueError(f"Missing software components: {', '.join(missing)}")
    libvirt_versions = {value for name, value in packages.items() if name.startswith("libvirt")}
    if len(libvirt_versions) != 1:
        raise ValueError("Expected libvirt packages to be present and share one version")

    upstream_version = version.rsplit(".", 1)[0]
    component_lines = [f"{name} {packages[name]}" for name in COMPONENTS]
    component_lines.append(f"libvirt* {libvirt_versions.pop()}")
    if package_changes is None:
        package_changes = f"| Package | Previous version | {version} |\n| --- | --- | --- |\n"
    return (
        "## Changes\n\n"
        "The following packages have been upgraded, to address the mentioned CVEs:\n\n"
        "<!-- Add package upgrades and CVEs manually. -->\n\n"
        "## Changes in Package Versions\n\n"
        f"{package_changes}\n"
        f"SCI {upstream_version}.X releases are based on the upstream releases "
        f"[{upstream_version}](https://github.com/gardenlinux/gardenlinux/releases/tag/{upstream_version})\n\n"
        "## Software Component Versions\n\n"
        "```\n" + "\n".join(component_lines) + "\n```\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, help="OCI repository, e.g. ghcr.io/owner/repo")
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True, help="Tagged commit SHA")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error(f"Invalid release version: {args.version!r}")
    previous_version = previous_release(args.version, args.commit)
    previous_commit = subprocess.run(
        ["git", "rev-parse", f"refs/tags/{previous_version}^{{commit}}"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    index, current = fetch_release_manifests(args.repository, args.version, args.commit)
    _, previous = fetch_release_manifests(args.repository, previous_version, previous_commit)
    changes = render_package_changes(previous.values(), current.values(), previous_version, args.version)
    manifest = current[select_image(index)]
    args.output.write_text(render_release_notes(manifest, args.version, changes), encoding="utf-8")


if __name__ == "__main__":
    main()
