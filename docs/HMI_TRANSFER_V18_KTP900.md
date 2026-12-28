# HMI Transfer V18 / KTP900 test scaffold

Transfer and cancellation each require their own G97 owner decision. See [deployment requirements](../README.md#设备操作依赖).

SuperPLC exposes a fail-closed transfer workflow for TIA Portal V18 Classic
Basic/Comfort panels whose connected device identity contains `KTP900`.

## MCP workflow

1. Attach to the already open V18 project and connect the Classic HMI.
2. Call `superplc_hmi_transfer_capabilities`.
3. Call `superplc_hmi_transfer_preview` with the panel IPv4 address. The default
   preview compiles the HMI and creates a short-lived token.
4. Review the exact target, device context, compile result, and blockers.
5. Call `superplc_hmi_transfer_apply` with that token and the exact confirmation
   `TRANSFER_TO_KTP900`.
6. Poll `superplc_hmi_transfer_status`. Use
   `superplc_hmi_transfer_cancel` with `CANCEL_HMI_TRANSFER` only when needed.

The profile is software-only over Ethernet. OS update, factory reset, Unified
panels, and arbitrary panel families are intentionally excluded.

## Transfer helper boundary

Siemens' public TIA Openness API does not provide a supported Classic panel
download method. The MCP therefore owns validation, compile, token binding,
auditing, process isolation, and status reporting, while actual transmission is
delegated to a separately validated executable:

`SUPERPLC_HMI_TRANSFER_HELPER=C:\absolute\path\to\helper.exe`

The helper is invoked without a shell:

`helper.exe --plan <absolute-plan.json> --result <absolute-result.json>`

It must write UTF-8 JSON to the requested result path. The preview binds the
SHA-256 of the executable; apply refuses if it changes. Until a validated helper
is configured, capability inspection and preview work but apply is unavailable.

Never implement the helper with UI clicks. It must use a deterministic Siemens
V18 transfer mechanism, validate the exact KTP900 target, and return a
machine-readable success or failure result.
