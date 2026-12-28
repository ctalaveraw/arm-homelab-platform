"""Repository-only reference closure; no real unit, credential, or host access."""
import ast
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts/quietmesh"
PLAYBOOKS = ROOT / "ansible/playbooks"
TEMPLATES = ROOT / "ansible/templates"

# Runtime names are compatibility contracts, not presentation names.
ENTRY_POINTS = {"recovery-notify.py": "quietmesh-recovery-notify.py",
                "notify-sample.sh": "quietmesh-notify-sample"}
UNITS = {"quietmesh-notify-sample.service", "quietmesh-notify-send.service",
         "quietmesh-notify-canary.service", "quietmesh-notify-sample.timer", "quietmesh-notify-send.timer"}
DORMANT = {"notification_bundle.py"}


def installation():
    main = (PLAYBOOKS / "quietmesh-notify.yml").read_text()
    backup = (PLAYBOOKS / "quietmesh-notify-backup.yml").read_text()
    pairs = re.findall(r"\{src: ([\w.-]+), dest: ([\w.-]+), mode: '(?:0644|0755)'\}", main)
    helpers = re.findall(r"^        - (notification_[\w]+\.py)$", backup, re.MULTILINE)
    return main, backup, pairs, helpers


class WiringTests(unittest.TestCase):
    def test_source_dest_and_acceptance_references_match(self):
        main, _, pairs, helpers = installation()
        mapping = dict(pairs)
        self.assertEqual(len(pairs), len(mapping))
        self.assertEqual(len(set(mapping.values())), len(mapping))
        self.assertEqual({source: mapping[source] for source in ENTRY_POINTS}, ENTRY_POINTS)
        self.assertTrue(DORMANT.isdisjoint(mapping))
        self.assertEqual(set(re.findall(r"^      - (quietmesh-notify-[\w.-]+)$", main, re.MULTILINE)), UNITS)
        acceptance = (SCRIPTS / "notify-accept.sh").read_text()
        for source, dest in pairs:
            self.assertTrue((SCRIPTS / source).is_file(), source)
            reference = f"{source}:/usr/local/libexec/{dest}"
            if source == "recovery-notify.py":
                self.assertIn(f"program=/usr/local/libexec/{dest}", acceptance)
                reference = f"{source}:$program"
            self.assertIn(reference, acceptance)
        for helper in helpers:
            self.assertTrue((SCRIPTS / helper).is_file(), helper)
        self.assertEqual(set(helpers), {
            "notification_storage_layout.py", "notification_recovery_backup.py",
            "notification_operational_evidence.py", "notification_checkpoint_review.py",
            "notification_route_authority.py", "notification_routing.py", "notification_adapters.py",
            "notification_custody.py", "notification_credential_custody.py",
        })
        self.assertEqual(len(helpers), len(set(helpers)))
        self.assertNotIn("notification_pbs_custody.py", helpers)

    def test_installed_module_import_closure_and_isolated_entrypoint(self):
        _, _, pairs, helpers = installation()
        installed = dict(pairs + [(name, name) for name in helpers])
        for source in installed:
            if not source.endswith(".py"):
                continue
            tree = ast.parse((SCRIPTS / source).read_text())
            for node in tree.body:
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                else:
                    continue
                for name in names:
                    if name.startswith("notification_"):
                        self.assertIn(name + ".py", installed)
                        self.assertEqual(installed[name + ".py"], name + ".py")
        with tempfile.TemporaryDirectory() as name:
            target = Path(name)
            for source, destination in pairs:
                shutil.copyfile(SCRIPTS / source, target / destination)
            result = subprocess.run([sys.executable, "-IB", str(target / ENTRY_POINTS["recovery-notify.py"]),
                                     "provider-self-test"], cwd=target, text=True, capture_output=True,
                                    timeout=20, check=True)
            self.assertIn("PASS isolated provider contract", result.stdout)
            self.assertNotIn("HOLD", result.stdout)

    def test_systemd_entrypoints_and_timer_edges(self):
        main, backup, pairs, helpers = installation()
        installed = {dest for _, dest in pairs} | set(helpers)
        all_units = UNITS | {"quietmesh-notify-backup.service", "quietmesh-notify-backup.timer"}
        for unit in all_units:
            text = (TEMPLATES / (unit + ".j2")).read_text()
            if unit.endswith(".timer"):
                service = unit.removesuffix(".timer") + ".service"
                # systemd defaults foo.timer to foo.service when Unit= is absent.
                explicit = re.findall(r"^Unit=(.+)$", text, re.MULTILINE)
                self.assertIn(explicit, ([], [service]))
                self.assertIn(service, all_units)
            else:
                start = next(line for line in text.splitlines() if line.startswith("ExecStart="))
                names = re.findall(r"/usr/local/libexec/([\w.-]+)", start)
                self.assertEqual(len(names), 1)
                self.assertIn(names[0], installed)
                self.assertNotIn("routed_delivery_cycle", start)
        send = (TEMPLATES / "quietmesh-notify-send.service.j2").read_text()
        self.assertIn("quietmesh-recovery-notify.py send ", send)
        self.assertIn("User=quietmesh-notify", send)
        self.assertIn("ReadWritePaths=/srv/storage/state/services/quietmesh-notify/sender", send)
        self.assertIn("quietmesh_notify_activate | default(false) | bool", main)
        self.assertIn("quietmesh_notify_backup_activate | default(false) | bool", backup)
        self.assertIn("quietmesh-notify-backup.service", backup)

    def test_parent_compatibility_alias_is_still_forwarding(self):
        canonical = SCRIPTS / "portable-capability-acceptance.sh"
        legacy = SCRIPTS / "portable-p2-offline-accept.sh"
        # Static only; the parent's own fixture exercises both invocations.
        self.assertTrue(canonical.is_file())
        self.assertIn('exec bash "$(dirname -- "${BASH_SOURCE[0]}")/portable-capability-acceptance.sh" "$@"',
                      legacy.read_text())
        for script in (canonical, legacy):
            subprocess.run(["bash", "-n", str(script)], check=True, timeout=5)


if __name__ == "__main__":
    unittest.main()
