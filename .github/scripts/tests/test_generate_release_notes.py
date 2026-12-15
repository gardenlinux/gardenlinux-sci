"""Run with: python3 -m unittest discover -s .github/scripts/tests -v."""

import importlib.util
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "generate-release-notes.py"
spec = importlib.util.spec_from_file_location("release_notes", SCRIPT)
notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notes)

IMAGE_DIGEST = "sha256:" + "a" * 64
PACKAGE_DIGEST = "sha256:" + "b" * 64


def image_descriptor(features="base,sci,_usi", architecture="amd64"):
    return {
        "digest": IMAGE_DIGEST,
        "platform": {"architecture": architecture},
        "annotations": {"feature_set": features},
    }


def package_manifest():
    lines = [f"{name} 1.2.3~bp1877" for name in notes.COMPONENTS]
    lines.extend(["libvirt0:amd64 12.7.0", "libvirt-daemon 12.7.0"])
    return "\n".join(lines)


class ReleaseNotesTests(unittest.TestCase):
    def test_package_changes_union_all_images(self):
        before = ["common 1\narm-only:arm64 1\nfeature-only 2\nremoved 3",
                  "common 1\nmulti 1\nmulti 2"]
        after = ["common 1\narm-only:arm64 2\nfeature-only 4\nadded 5",
                 "common 1\nmulti 2\nmulti 3"]
        table = notes.render_package_changes(before, after, "2150.17.0", "2150.17.1")
        self.assertEqual(table, (
            "| Package | 2150.17.0 | 2150.17.1 |\n| --- | --- | --- |\n"
            "| added | — | `5` |\n"
            "| arm-only:arm64 | `1` | `2` |\n"
            "| feature-only | `2` | `4` |\n"
            "| multi | `1` | `3` |\n"
            "| removed | `3` | — |\n"
        ))
        body = notes.render_release_notes(package_manifest(), "2150.17.1", table)
        self.assertIn("## Changes in Package Versions\n\n" + table + "\nSCI", body)

    def test_package_changes_omit_shared_versions(self):
        table = notes.render_package_changes(
            ["gardenlinux-update 0.9gl4+bp1877\nignition 2.26.0-0gl0~bp1877",
             "gardenlinux-update 0.9gl6+bp1877\nignition 2.26.0-0gl2~bp1877"],
            ["gardenlinux-update 0.9gl4+bp1877\nignition 2.26.0-0gl0~bp1877",
             "gardenlinux-update 0.9gl7+bp1877\nignition 2.26.0-0gl3~bp1877"],
            "1877.28.2", "1877.30.0",
        )
        self.assertIn("| gardenlinux-update | `0.9gl6+bp1877` | `0.9gl7+bp1877` |", table)
        self.assertIn("| ignition | `2.26.0-0gl2~bp1877` | `2.26.0-0gl3~bp1877` |", table)
        self.assertNotIn("0.9gl4", table)
        self.assertNotIn("2.26.0-0gl0", table)

    def test_package_union_deduplicates_and_ignores_image_order(self):
        before = ["curl 1\nlibvirt0:amd64 2", "curl 1\nlibvirt0:arm64 2"]
        table = notes.render_package_changes(before, list(reversed(before)) + ["curl 1"], "1.0.0", "1.0.1")
        self.assertEqual(len(table.splitlines()), 2)
        with self.assertRaisesRegex(ValueError, "Invalid package manifest"):
            notes.package_versions(["invalid"])

    def test_fetches_every_architecture_and_feature_set_once(self):
        images = [image_descriptor(), image_descriptor(architecture="arm64"),
                  image_descriptor("base,scidev,_pxe")]
        for i, image in enumerate(images):
            image["digest"] = "sha256:" + str(i) * 64
        index = {"manifests": images + [images[0]]}
        with patch.object(notes, "fetch_manifest", return_value=index), patch.object(
            notes, "fetch_image_packages", side_effect=["curl 1", "arm-only 2", "dev-only 3"]
        ) as fetch:
            returned_index, manifests = notes.fetch_release_manifests("repo", "2150.17.1", "abcdef12")
        self.assertEqual(returned_index, index)
        self.assertEqual(list(manifests.values()), ["curl 1", "arm-only 2", "dev-only 3"])
        self.assertEqual(fetch.call_count, 3)
        for call, image in zip(fetch.call_args_list, images):
            self.assertEqual(call.args, ("repo", image["digest"], "2150.17.1", "abcdef12"))

    def test_empty_release_index_fails(self):
        with patch.object(notes, "fetch_manifest", return_value={"manifests": []}):
            with self.assertRaisesRegex(ValueError, "No images"):
                notes.fetch_release_manifests("repo", "2150.17.1", "abcdef12")

    def test_previous_release_uses_numeric_order_and_release_line(self):
        result = subprocess.CompletedProcess([], 0, stdout=(
            "2150.9.0\n2150.17.0\n2150.17.1\n2150.17.2\n1877.99.9\n3000.0.0\nv2150.17.0\n"
        ))
        with patch.object(notes.subprocess, "run", return_value=result) as run:
            self.assertEqual(notes.previous_release("2150.17.1", "abcdef12"), "2150.17.0")
            self.assertEqual(notes.previous_release("2150.18.0", "abcdef12"), "2150.17.2")
            self.assertEqual(run.call_args.args[0], ["git", "tag", "--merged", "abcdef12"])
            with self.assertRaisesRegex(ValueError, "No previous release"):
                notes.previous_release("2150.8.0", "abcdef12")

    def test_template_and_component_order(self):
        body = notes.render_release_notes(package_manifest(), "1877.30.1")
        self.assertIn("## Changes\n", body)
        self.assertNotIn("CVE-", body)
        self.assertIn("| Package | Previous version | 1877.30.1 |\n| --- | --- | --- |\n\n", body)
        self.assertIn("SCI 1877.30.X", body)
        self.assertIn("https://github.com/gardenlinux/gardenlinux/releases/tag/1877.30)", body)
        components = body.split("```\n")[1].splitlines()
        self.assertEqual(components, [f"{name} 1.2.3~bp1877" for name in notes.COMPONENTS] + ["libvirt* 12.7.0"])

    def test_future_release_line(self):
        body = notes.render_release_notes(package_manifest(), "3000.4.2")
        self.assertIn("SCI 3000.4.X", body)
        self.assertIn("releases/tag/3000.4)", body)

    def test_missing_component_fails(self):
        manifest = package_manifest().replace("curl 1.2.3~bp1877\n", "")
        with self.assertRaisesRegex(ValueError, "Missing software components: curl"):
            notes.render_release_notes(manifest, "1877.30.1")

    def test_missing_or_inconsistent_libvirt_fails(self):
        for manifest in (
            "\n".join(f"{name} 1" for name in notes.COMPONENTS),
            package_manifest().replace("libvirt-daemon 12.7.0", "libvirt-daemon 12.8.0"),
        ):
            with self.subTest(manifest=manifest), self.assertRaisesRegex(ValueError, "libvirt"):
                notes.render_release_notes(manifest, "1877.30.1")

    def test_architecture_qualifiers(self):
        self.assertEqual(notes.parse_packages("curl:amd64 1:2.3+gl0~bp1877\n\n"), {"curl": "1:2.3+gl0~bp1877"})
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            notes.parse_packages("curl:amd64 1\ncurl:arm64 2")

    def test_invalid_manifest_or_version_fails(self):
        with self.assertRaisesRegex(ValueError, "Invalid package manifest"):
            notes.parse_packages("not a package line")
        with self.assertRaisesRegex(ValueError, "Invalid release version"):
            notes.render_release_notes(package_manifest(), "v1877.30.1")

    def test_selects_only_amd64_sci_usi(self):
        index = {"manifests": [
            image_descriptor("base,controlplane,_usi"),
            image_descriptor("base,sci,scidev,_usi,_usidev"),
            image_descriptor("base,sci,_pxe"),
            image_descriptor(architecture="arm64"),
            image_descriptor(),
        ]}
        self.assertEqual(notes.select_image(index), IMAGE_DIGEST)

    def test_missing_or_ambiguous_image_fails(self):
        for images in ([], [image_descriptor(), image_descriptor()]):
            with self.subTest(images=images), self.assertRaisesRegex(ValueError, "exactly one"):
                notes.select_image({"manifests": images})

    def test_invalid_digest_fails(self):
        with self.assertRaisesRegex(ValueError, "Invalid OCI digest"):
            notes.checked_digest({"digest": "not-a-digest"})

    def test_fetches_only_package_blob_and_checks_provenance(self):
        index = {"manifests": [image_descriptor()]}
        image = {
            "annotations": {"version": "1877.30.1", "commit": "a18d4cf3"},
            "layers": [{"mediaType": notes.MANIFEST_MEDIA_TYPE, "digest": PACKAGE_DIGEST}],
        }
        result = subprocess.CompletedProcess([], 0, stdout=package_manifest())
        with patch.object(notes, "fetch_manifest", side_effect=[index, image]) as fetch, patch.object(notes.subprocess, "run", return_value=result) as run:
            self.assertEqual(notes.fetch_package_manifest("ghcr.io/owner/repo", "1877.30.1", "a18d4cf3" + "0" * 32), package_manifest())
            self.assertEqual(fetch.call_args_list[1].args[0], f"ghcr.io/owner/repo@{IMAGE_DIGEST}")
            self.assertEqual(run.call_args.args[0], ["oras", "blob", "fetch", "--output", "-", f"ghcr.io/owner/repo@{PACKAGE_DIGEST}"])

    def test_wrong_image_version_or_commit_fails(self):
        for annotations in (
            {"version": "1877.30.0", "commit": "a18d4cf3"},
            {"version": "1877.30.1", "commit": "ffffffff"},
        ):
            with self.subTest(annotations=annotations), patch.object(notes, "fetch_manifest", side_effect=[{"manifests": [image_descriptor()]}, {"annotations": annotations}]):
                with self.assertRaisesRegex(ValueError, "does not match"):
                    notes.fetch_package_manifest("ghcr.io/owner/repo", "1877.30.1", "a18d4cf3")

    def test_missing_or_ambiguous_package_layer_fails(self):
        layer = {"mediaType": notes.MANIFEST_MEDIA_TYPE, "digest": PACKAGE_DIGEST}
        for layers in ([], [layer, layer]):
            image = {"annotations": {"version": "1877.30.1", "commit": "a18d4cf3"}, "layers": layers}
            with self.subTest(layers=layers), patch.object(notes, "fetch_manifest", side_effect=[{"manifests": [image_descriptor()]}, image]):
                with self.assertRaisesRegex(ValueError, "package manifest layer"):
                    notes.fetch_package_manifest("ghcr.io/owner/repo", "1877.30.1", "a18d4cf3")


if __name__ == "__main__":
    unittest.main()
