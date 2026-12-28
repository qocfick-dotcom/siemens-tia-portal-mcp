"""Offline contract check against installed TIA PublicAPI metadata. No portal instance."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

from src.download_policy import CALLBACKS


# Separate contexts let different Portal installations expose the same SDK version.
# Inspect only exported metadata. Do not construct a configuration or a TiaPortal.
_PROBE = r"""
$ErrorActionPreference = 'Stop'
foreach ($path in ([Console]::In.ReadToEnd() | ConvertFrom-Json)) {
    $context = [System.Runtime.Loader.AssemblyLoadContext]::new($path, $true)
    $hmi = Join-Path (Split-Path $path) 'Siemens.Engineering.Hmi.dll'
    if (Test-Path -LiteralPath $hmi) { $null = $context.LoadFromAssemblyPath($hmi) }
    $api = $context.LoadFromAssemblyPath($path)
    $base = $api.GetType('Siemens.Engineering.Download.Configurations.DownloadConfiguration', $true)
    $delegate = $api.GetType('Siemens.Engineering.Download.DownloadConfigurationDelegate', $true)
    $provider = $api.GetType('Siemens.Engineering.Download.DownloadProvider', $true)
    $signature = [type[]]@($api.GetType('Siemens.Engineering.Connection.IConfiguration'), $delegate,
                           $delegate, $api.GetType('Siemens.Engineering.Download.DownloadOptions'))
    if (!$provider.GetMethod('Download', $signature) -or !$delegate.GetMethod('Invoke', [type[]]@($base))) {
        throw "Expected the pre/post callback contract in $path"
    }
    $rows = foreach ($t in $api.GetExportedTypes()) {
        if ($t.IsAbstract -or !$base.IsAssignableFrom($t)) { continue }
        $kind = 'none'
        $values = @()
        $selection = $t.GetProperty('CurrentSelection')
        $check = $t.GetProperty('Checked')
        if ($selection -or $check) {
            $property = if ($selection) { $selection } else { $check }
            if (!$property.GetMethod.IsPublic -or !$property.SetMethod.IsPublic) {
                throw "Expected public read/write access on $($t.FullName)"
            }
            $kind = $property.Name
            if ($selection) {
                $values = [Enum]::GetNames($selection.PropertyType)
            } elseif ($check.PropertyType -ne [bool]) {
                throw "Expected Boolean Checked on $($t.FullName)"
            }
        } elseif ($t.GetMethod('SetPassword', [type[]]@([System.Security.SecureString]))) {
            $kind = 'SetPassword'
        }
        @{name=$t.Name; namespace=$t.Namespace; kind=$kind; values=$values}
    }
    ConvertTo-Json -Compress -Depth 5 -InputObject @($rows)
    $context.Unload()
}
"""


class DownloadSdk(unittest.TestCase):
    def test_installed_callback_contracts(self):
        roots = {Path(os.environ.get("ProgramFiles", r"C:\Program Files")), Path(r"D:\Program Files")}
        sdks = sorted(path for root in roots
                      for path in (root / "Siemens/Automation").glob("Portal V*/PublicAPI/V*/Siemens.Engineering.dll")
                      if re.fullmatch(r"V\d+(?:\.\d+)?", path.parent.name) and
                      int(path.parent.name[1:].split(".")[0]) >= 15)
        if not sdks or not shutil.which("pwsh"):
            self.skipTest("Requires TIA PublicAPI V15+ and PowerShell 7")
        probe = subprocess.run(
            ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _PROBE],
            input=json.dumps([str(path) for path in sdks]), capture_output=True, encoding="utf-8",
            timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(0, probe.returncode, probe.stderr)
        results = probe.stdout.splitlines()
        self.assertEqual(len(sdks), len(results))
        for path, line in zip(sdks, results):
            rows = json.loads(line)
            names = {row["name"] for row in rows}
            with self.subTest(sdk=str(path)):
                self.assertTrue(rows)
                self.assertEqual(len(rows), len(names), "Ambiguous .NET callback names")
                self.assertEqual(set(), names - CALLBACKS.keys())
                if path.parent.name == "V20":
                    self.assertEqual(names, set(CALLBACKS))
            for row in rows:
                with self.subTest(sdk=str(path), callback=row["name"]):
                    kind, allowed, reason = CALLBACKS[row["name"]]
                    self.assertEqual(row["kind"], kind)
                    self.assertTrue(reason)
                    if allowed is None:
                        continue
                    self.assertEqual("Siemens.Engineering.Download.Configurations", row["namespace"])
                    if kind == "CurrentSelection":
                        self.assertIn(allowed, row["values"])
                    elif kind == "Checked":
                        self.assertIs(allowed, True)
                    else:
                        self.fail(f"{kind} must not silently accept an action")
