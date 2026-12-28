"""MCP surface for SIMATIC Web API. Changes require G97 and PLC authorization."""
PREFIX = "superplc_webapi_"


def integer(low, high, default=None):
    spec = dict(type="integer", minimum=low, maximum=high)
    if default is not None:
        spec["default"] = default
    return spec


def choice(*items):
    return dict(type="string", enum=list(items), default=items[0])


def strings(item, maximum=500):
    return dict(type="array", items=item, minItems=1, maxItems=maximum)


TEXT = dict(type="string", minLength=1, maxLength=512)
SYMBOL = dict(TEXT, maxLength=1024, description='PLC symbol, e.g. "DB_Auto".Station[2].Step')
MODE = choice("simple", "raw")
BOOL = dict(type="boolean", default=False)
LANG = dict(TEXT, default="auto", description="auto, zh-CN, en-US, or another configured language")
R_ID = integer(1, 2)
ENDPOINT = dict(host=dict(TEXT, description="Explicit PLC DNS name or IP only"), port=integer(1, 65535, 443),
                timeout=integer(1, 30, 8))
HTTPS = dict(ENDPOINT, ca_file=dict(TEXT, description="Local absolute path to trusted PEM CA"),
             certificate_sha256=dict(TEXT, description="Exact independently verified leaf certificate SHA-256"))


def tool(description, fields=None, *required):
    return dict(description=description, category="webapi",
                input_schema=dict(type="object", properties=fields or {},
                                  required=list(required), additionalProperties=False))


def command(description, fields, *required):
    return dict(tool(description + " Device changes require owner confirmation in DingTalk.",
                     fields, *required), danger_level="high")


VALUE = dict(description="Siemens simple JSON value (64-bit integers as decimal strings), or raw bytes.",
             anyOf=[dict(type=k) for k in ("boolean", "number", "string", "object")] +
                   [dict(type="array", items=integer(0, 255), minItems=1, maxItems=65535)])
WRITE_ITEM = dict(type="object", properties=dict(target=SYMBOL, value=VALUE, mode=MODE),
                  required=["target", "value"], additionalProperties=False)
METHOD = dict(TEXT, description="Exact Siemens method from this CPU's Api.Browse")
PARAMS = dict(type="object", additionalProperties=True, description="Siemens named JSON-RPC parameters only")

_TOOLS = {
    "certificate": tool("Preview the TLS certificate and SHA-256 fingerprint only. No login, trust or HTTP.",
                        ENDPOINT, "host"),
    "discover": tool("Query one public Web API metadata method on an explicit HTTPS endpoint before login. "
                     "Defaults to Api.Browse. Never changes the active session.",
                     dict(HTTPS, method=choice("Api.Browse", "Api.GetAuthenticationMode", "Api.GetPasswordPolicy",
                                               "Api.Ping", "Api.Version", "Api.GetPermissions")), "host"),
    "connect": tool("Open one HTTPS Siemens Web API session. Verify CA or independently confirmed SHA-256 pin. "
                    "Omit both credentials for Anonymous. Older projects can specify Everybody. PLC enforces credentials.",
                    dict(HTTPS, username=TEXT, password_env=dict(TEXT, description="Broker environment key SUPERPLC_WEBAPI_* only"),
                         mode=dict(type="string", enum=["static", "disabled", "local", "umc"])),
                    "host"),
    "status": tool("Check target, certificate, session, CPU-advertised methods, read methods and account permissions. "
                   "Local session state only. Use cpu_status for live RUN/STOP."),
    "disconnect": tool("Log out the selected Web API session and discard its local credentials."),
    "browse": tool("Browse online PLC tags, optimized DBs, child members or metadata by symbolic path.",
                   dict(var=SYMBOL, mode=choice("children", "var"),
                        types=strings(choice("data_blocks", "tags", "code_blocks"), 3),
                        limit=integer(1, 1000, 200), offset=integer(0, 1000000, 0))),
    "read": tool("Read one online symbolic variable. Check good, ok and timestamp.",
                 dict(target=SYMBOL, mode=MODE), "target"),
    "read_many": tool("Batch up to 500 symbolic reads including optimized DB members. Per-item quality and errors. "
                      "Use snapshot(protocol=webapi) for strict quality checks.", dict(targets=strings(SYMBOL), mode=MODE), "targets"),
    "db_live": tool("Read accessible leaves of an optimized or standard DB, structure or array. "
                    "Prefer selected relative members. Check truncation and individual failures.",
                    dict(var=SYMBOL, members=strings(SYMBOL), max_depth=integer(1, 8, 4),
                         limit=integer(1, 500, 100), mode=MODE), "var"),
    "cpu_status": tool("Read actual PLC operating mode. Optional details include supported CPU diagnostics. "
                       "An online engineering session alone cannot establish RUN.", dict(details=BOOL, redundancy_id=R_ID)),
    "diagnostic_buffer": tool("Read CPU diagnostic buffer including event times and optional details. No acknowledgement.",
                              dict(language=LANG, count=integer(0, 100, 20), detailed=BOOL)),
    "alarms": tool("Read CPU alarms without acknowledging them.", dict(language=LANG, count=integer(0, 100, 20), alarm_id=TEXT)),
    "syslog": tool("Read a bounded CPU system log page, subject to separate syslog permission.",
                   dict(count=integer(0, 20, 20), first=integer(0, 2**53-1, 0), redundancy_id=R_ID)),
    "cpu_info": tool("Read selected CPU diagnostics. Performance includes cycle, load and memory when supported.",
                     dict(section=choice("performance", "identity", "time", "project", "communication", "safety", "redundancy", "api"),
                          redundancy_id=R_ID)),
    "modules": tool("Browse modules or inspect a hardware ID for status, LEDs, identification, parameters or safety data.",
                    dict(view=choice("browse", "status", "leds", "identification", "parameters", "safety"),
                         hwid=integer(0, 65535), language=LANG, im_number=integer(0, 3, 0),
                         im_type=choice("actual", "configured"))),
    "technology": tool("Browse technology objects or read selected technology diagnostics by symbol.",
                       dict(targets=strings(SYMBOL), mode=MODE)),
    "query": tool("Invoke a read-only Siemens method with native named parameters, including Files.Browse, "
                  "WebApp.BrowseResources and WebServer.ReadDefaultPage. See webapi_status.read_methods.",
                  dict(method=METHOD, params=PARAMS), "method"),
    "write": command("Write one online PLC symbol (including optimized DB members) and read back immediately. "
                     "G97 binds current values, targets and writes. Check outcome, never replay unknown results.",
                     WRITE_ITEM["properties"], "target", "value"),
    "write_many": command("Write distinct symbols and verify each by readback. Non-atomic. Do not assume ordering or retry a batch.",
                          dict(items=strings(WRITE_ITEM)), "items"),
    "db_write": command("Write a group of optimized or standard DB members in one call, then read back. "
                        "Use var for the DB/branch and members for relative paths mapped to values. Non-atomic.",
                        dict(var=SYMBOL, members=dict(type="object", additionalProperties=VALUE,
                                                    minProperties=1, maxProperties=500), mode=MODE), "var", "members"),
    "set_mode": command("Request a PLC operating mode and report the immediate observed mode separately. "
                        "A separate G97 owner decision is required for RUN or STOP. Never retries.",
                        dict(mode=dict(type="string", enum=["run", "stop"]), redundancy_id=R_ID), "mode"),
    "acknowledge": command("Acknowledge one alarm using the Siemens acknowledgement ID from the alarm record.",
                           dict(id=TEXT), "id"),
    "set_time": command("Set the PLC system clock from an ISO 8601 timestamp and report the observed time if available.",
                        dict(timestamp=TEXT), "timestamp"),
    "call": command("Execute one CPU-advertised Siemens method with official params. May change PLC state. "
                    "G97 binds method and arguments. Variable writes include readback. "
                    "Use webapi_transfer for binary operations, connect/disconnect for login/logout, "
                    "credential changes are not supported here. No automatic retry.",
                    dict(method=METHOD, params=PARAMS), "method"),
    "transfer": command("Transfer a local file via the Siemens ticket protocol. Method selects direction. "
                        "Includes PLC backup/restore, data logs, service/profiling data, WebApp resources and Files. "
                        "Restore can replace the station. DownloadAndClear clears data. No implicit CPU mode changes.",
                        dict(method=METHOD, params=PARAMS, local_path=dict(TEXT, maxLength=32767),
                             overwrite=BOOL, expected_sha256=TEXT), "method", "local_path"),
}
WEB_SPECS = {PREFIX + key: value for key, value in _TOOLS.items()}
WEB_CHANGES = frozenset(k for k, spec in WEB_SPECS.items() if spec.get("danger_level") == "high")
WEB_READS = frozenset(PREFIX + key for key in (
    "discover", "status", "browse", "read", "read_many", "db_live", "cpu_status",
    "diagnostic_buffer", "alarms", "syslog", "cpu_info", "modules", "technology", "query",
))
