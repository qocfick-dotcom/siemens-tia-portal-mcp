"""TIA Openness PLC downloads. Select exactly one reviewed value or stop the callback."""
from __future__ import annotations

KEEP_USERS = "KeepOnlineUserManagementData"
SOFTWARE = {"software", "software_changes"}
HARDWARE = {"hardware", "hardware_and_software", "hardware_and_software_changes"}
FULL = {"software", "hardware_and_software"}
SCOPES = SOFTWARE | HARDWARE

# The third column describes the scope for an allowed choice or the reason for a refusal.
# This is the V20 public type inventory. Older releases expose subsets of these types.
E, B, PASSWORD = "CurrentSelection", "Checked", "SetPassword"
CALLBACKS = {
    "UserManagementDownload": (E, KEEP_USERS, "preserve all online users"),
    "ConsistentBlocksDownload": (E, "ConsistentDownload", "software-only"),
    "AlarmTextLibrariesDownload": (E, "ConsistentDownload", "includes software"),
    "AllBlocksDownload": (E, "DownloadAllBlocks", "full software"),
    "OverwriteSystemData": (E, "Overwrite", "includes hardware"),
    "CheckBeforeDownload": (B, True, "pre-download checks"),
    "StopModules": (E, "NoAction", "never stop a module"),
    "StopHSystem": (E, "NoAction", "never stop an H system"),
    "StopHSystemOrModule": (E, "NoAction", "never stop an H system or module"),
    "StartModules": (E, "NoAction", "never start a module"),
    "StartBackupModules": (E, "NoAction", "never start or switch CPUs"),
    "SwitchBackupToPrimary": (E, "NoAction", "never switch CPUs"),
    "LoadIdentificationData": (E, "LoadNothing", "leave device identification unchanged"),
    "ActiveTestCanBeAborted": (E, None, "active commissioning might be interrupted"),
    "ActiveTestCanPreventDownload": (E, None, "active test must be reviewed"),
    "DataBlockReinitialization": (E, None, "would stop CPU or reset DB values"),
    "DifferentTargetConfiguration": (E, None, "target differs from configured hardware"),
    "ExpandDownload": (E, None, "cannot expand the approved scope"),
    "InitializeMemory": (E, None, "would initialize memory"),
    "OverwriteOnMemoryCard": (E, None, "memory card overwrite is outside scope"),
    "ProtectionLevelChanged": (E, None, "cannot lower CPU protection"),
    "ResetModule": (E, None, "cannot reset modules"),
    "SafetyProgram": (E, None, "safety program requires its own review"),
    "SelectiveDeleteDownload": (E, None, "dynamic certificate deletion"),
    "TargetForSoftware": (E, None, "cannot select a different CPU or simulator"),
    "WaitOnReboot": (E, None, "PC reboot is outside PLC scope"),
    "DownloadCheckConfiguration": (B, None, "unidentified check"),
    "AcceptDownloadOfUnencryptedSensitiveData": (B, None, "sensitive data must stay encrypted"),
    "DeleteWebApplication": (B, None, "cannot delete a web application"),
    "DowngradeTargetDevice": (B, None, "cannot downgrade the target"),
    "DownloadWebApplication": (B, None, "web application transfer is outside PLC scope"),
    "FitHmiComponents": (B, None, "HMI version change requires separate review"),
    "OverwriteHmiData": (B, None, "PLC download does not authorize HMI data replacement"),
    "OverwriteTargetLanguages": (B, None, "target languages differ from project"),
    "ReplaceDownloadedData": (B, None, "cannot replace drive data"),
    "StartDriveDownloadCheckConfiguration": (B, None, "drive download is outside PLC scope"),
    "TurnOffSequence": (B, None, "cannot stop a sequence"),
    "UpdateWebApplication": (B, None, "cannot update a web application"),
    "UpgradeTargetDevice": (B, None, "cannot upgrade the target"),
    "BlockBindingPassword": (PASSWORD, None, "requires local authentication"),
    "ModuleReadAccessPassword": (PASSWORD, None, "requires local authentication"),
    "ModuleWriteAccessPassword": (PASSWORD, None, "requires local authentication"),
    "PlcMasterSecretPassword": (PASSWORD, None, "requires local authentication"),
    "DownloadCertificate": ("none", None, "dynamic certificate deletion"),
}
_POST = {"StartModules", "StartBackupModules", "SwitchBackupToPrimary", "WaitOnReboot"}
LIMITS = {
    "ConsistentBlocksDownload": SOFTWARE,
    "AlarmTextLibrariesDownload": SCOPES - {"hardware"},
    "AllBlocksDownload": FULL,
    "OverwriteSystemData": HARDWARE,
}


def options_for(options, scope):
    """Older DLLs lack incremental download. Never substitute a full transfer."""
    if scope not in SCOPES:
        raise ValueError("Unsupported download_scope.")
    if scope == "hardware":
        return options.Hardware
    if scope in FULL:
        software = options.Software
    else:
        software = getattr(options, "SoftwareOnlyChanges", None)
        if software is None:
            raise ValueError("Installed TIA API lacks SoftwareOnlyChanges. No full download substituted.")
    return options.Hardware | software if scope in HARDWARE else software


class Refusal(ValueError):
    pass


def select(configuration, phase, scope, entry, record):
    """No trial selections. A value counts as chosen only after exact readback."""
    import System

    kind = configuration.GetType()
    name = entry["type"] = kind.Name
    rule = CALLBACKS.get(name)
    if not rule:
        if "UserManagement" in name:
            raise Refusal(f"{name}: cannot verify {KEEP_USERS} on an unknown type")
        raise Refusal(f"Unhandled download configuration: {name}")
    field, required, reason = rule
    entry["property"] = field
    if required is None:
        raise Refusal(f"{name}: {reason}")
    namespace = getattr(kind, "Namespace", None)
    if isinstance(namespace, str) and namespace != "Siemens.Engineering.Download.Configurations":
        raise Refusal(f"Unhandled download configuration: {namespace}.{name}")
    if phase != ("post" if name in _POST else "pre"):
        raise Refusal(f"{name}: unexpected callback phase {phase}")
    if scope not in LIMITS.get(name, SCOPES):
        raise Refusal(f"{name} requires {reason}, received {scope}")
    entry["required"] = required
    prop = kind.GetProperty(field)
    if prop is None or prop.CanRead is False or prop.CanWrite is False:
        raise Refusal(f"{name} requires readable and writable {field} for {required}")
    if field == E:
        entry["available"] = list(System.Enum.GetNames(prop.PropertyType))
        if required not in entry["available"]:
            raise Refusal(f"{name} requires {required}, available={entry['available']}")
        value = System.Enum.Parse(prop.PropertyType, required)
    else:
        if prop.PropertyType.FullName != "System.Boolean":
            raise Refusal(f"{name} requires Boolean {field}")
        value = required
    if phase == "pre":
        record("pre_callback", "download pre-callback", dict(entry))
    prop.SetValue(configuration, value, None)
    actual = prop.GetValue(configuration, None)
    if actual != value or (field == B and type(actual) is not bool):
        raise Refusal(f"{name} requires {required}, selection readback mismatch")
    entry.update(chosen=required, handled=True)
