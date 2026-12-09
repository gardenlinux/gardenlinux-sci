#!/usr/bin/env python3
"""Generate SCI release notes from the published amd64 sci/_usi OCI image."""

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


def fetch_package_manifest(repository, version, commit):
    index = fetch_manifest(f"{repository}:{version}")
    image = fetch_manifest(f"{repository}@{select_image(index)}")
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


def render_release_notes(manifest, version):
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
    return (
        "## Changes\n\n"
        "The following packages have been upgraded, to address the mentioned CVEs:\n\n"
        "<!-- Add package upgrades and CVEs manually. -->\n\n"
        "## Changes in Package Versions\n\n"
        f"| Package | Previous version | {version} |\n"
        "| --- | --- | --- |\n\n"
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
    manifest = fetch_package_manifest(args.repository, args.version, args.commit)
    args.output.write_text(render_release_notes(manifest, args.version), encoding="utf-8")


if __name__ == "__main__":
    main()
