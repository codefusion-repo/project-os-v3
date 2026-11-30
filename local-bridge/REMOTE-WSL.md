# Remote WSL enrollment and verification

The existing supervised Local Bridge on dedicated WSL2 supports installation-level administration with local operator consent. Browser uses the existing OAuth subject and Jobs. The [revised #82 decision](https://github.com/codefusion-repo/project-os-v3/issues/82#issuecomment-7270850270) allows the supervised multi-project profile to have an empty registry. [#64](https://github.com/codefusion-repo/project-os-v3/issues/64#issuecomment-7270852487) will detect existing settings and ask for consent and resource selection when the requested operation requires them.

## Installation opt-in

1. On the reviewed installed version, run the existing setup module locally with the current instance root. It verifies the installed handler against the central receipt, reuses the existing private state, and asks only for operator consent. No repository, email, secret, or provider identifier is required.

   ```bash
   "$HOME/project-os-v3-central/local-bridge/.venv/bin/python" -I -m project_os_bridge.setup_instance \
     --root "$HOME/.project-os-bridge" --remote-wsl-enable
   ```

2. The opt-in uses the existing owner-private `state/remote-wsl-operations.json` (mode `0600`) with an empty project map. Existing valid approvals are preserved. The supervised multi-project profile may have an empty registry and no workspace grants. No provider is re-enrolled and no service is restarted by setup.
3. When the instance is idle and clear of unresolved effects, use the existing [local lifecycle](README.md#supervised-https-preparation-explicit-local-only) `stop`, `start` and `status` actions against the same `ROOT`. Verify authenticated health and refresh the Browser tool list. `remote_wsl_status()` reads installation-level status. Removing the manifest revokes administrative access immediately. Startup controls tool registration, and health reports live admission separately.

## Provider status without a repository

- `remote_wsl_status()` reports validated local provider configuration and availability, with upstream authentication `not_checked` and authorization `resource_required`. Infisical availability checks the private reader credential file without opening it. Resend availability checks the existing sending configuration locally. The status contains no provider or recipient identities. Staged and loaded enrollment counts distinguish an installation opt-in with no approved administrative target from a staged scope; they do not grant or attest access to any individual target.
- `infisical_resource_status(project_id)` checks only native project metadata and identity with the existing installation enrollment reader, without a repository, environment, folder, or new binding. For an already bound resource it reuses the exact live read grant and reader; revocation or a changed binding does not fall back to installation access. For an unbound resource the shared installation reader must already be configured, unchanged and available; Infisical enforces actual project access. The ID probe returns status only, never raw project metadata, environments, secret names or values. Alternatively `infisical_resource_status(project_name=...)` resolves exactly one accessible native name or slug using the existing installation reader and the provider's project list, verifies the selected ID and live local reader authority, and returns only that ID plus status. No listing of other projects, no arbitrary lookup URLs, no environment/path for discovery; ambiguous or inaccessible names fail closed. If the selected resource has a different configured reader, use its native ID and authorized reader instead. Optionally pass both `environment` and `path` to retain the existing narrowly authorized folder/secret-metadata probe; this still requires an exact live binding/read grant or an explicitly approved `infisical_read` manifest entry. Neither project metadata success nor enrollment credentials grant secret access, creation, public writes or build injection. Current consent and authentication remain required. During enrollment discover and persist only reusable native requirements; do not duplicate provider permissions or request recoverable data. The unified wizard belongs to #64.
- `codex_capabilities()` reads the authorized installation catalog without a checkout. It reuses the existing shared toolchain and worker; an actual implementation Job still requires the target repository and its execution grant.
- For Resend, `resend_installation_status(request_id)` reads the existing receipts for one terminal maintenance request. Use the request ID already returned by `maintenance_status`. The separate maintenance opt-in and an existing recipient scope for `installation` must be current. The response shows aggregate receipt states and leaves current provider authentication untested. An `accepted` receipt records historical provider acceptance. Inbox receipt remains `not_observed`. The read respects existing cutoff timestamps and takes no email address or sender input. Project Job receipts remain available through the scoped project flow below.

## Optional project enrollment

- When a repository operation is needed, prepare the selected existing checkout and its ignored project configuration through the [project enrollment contract](README.md#enroll-another-registered-repository). The repository ID must match the dedicated GitHub reader. The Bridge reuses the Git and GitHub CLI available on the supervised Linux path and checks Git's version and actual repository access.
- Reuse any already configured compatible installation toolchain; specify a project execution target only when the operation requires it. An owner must resolve missing binaries, credentials, provider membership, profile definitions or a legacy registry migration. The handler reports the affected prerequisite. Browser parameters contain no commands, paths, provider destinations or credential values.
- Review the installed Bridge SHA and the SHA-256 of the reviewed [enrollment handler](src/project_os_bridge/wsl_enrollment_v1.py). Stage an owner-private regular `state/remote-wsl-operations.json` with the following shape. The example uses synthetic values. Generate a fresh random 32-hex approval ID for initial provisioning or a newly authorized scope. Keep the file and each approval ID private.

```json
{
  "script_sha256": "<64 lowercase hex characters>",
  "projects": {
    "example": {
      "approval": "<32 lowercase hex characters>",
      "entry": {
        "config": "/absolute/operator-approved/checkout/.project-os/config.json",
        "repository": "example/repository",
        "repository_id": 123
      },
      "register": true,
      "grants_before": [],
      "grants_after": ["workspace_prepare"],
      "resend_recipient": "existing-internal-recipient@example.test"
    }
  }
}
```

`register: true` permits inserting that exact entry during initial provisioning. Use `false` when the project is already registered. `grants_before` is the exact approved local state before editing. `grants_after` preserves those grants and lists any explicitly authorized additions from the existing workspace operation vocabulary. Equal lists select verification of the grants. The manifest fixes the maximum authority at startup. Normal workspace access still requires the live registry and live grants. Administrative admission remains independent. The operation can change only the selected workspace grant entry. A grant present at startup that is subsequently removed cannot be restored by the running instance.

Omit `resend_recipient` to leave notifications outside the plan. A selected address must already be present in the owner-private Resend configuration and be authorized for internal notifications. The script adds the canonical project alias for that address alone. It preserves the sender, key, other aliases, recipient entries and delivery receipts. The new scope starts at enrollment time to exclude prior terminal events. A conflicting alias requires operator correction.

Omit `infisical` to leave Infisical outside the plan. Use `null` to reuse the existing policy, or supply the exact [approved policy fields](README.md#enroll-another-registered-repository) to repair a missing per-project policy. Policy installation is scoped to the selected alias and preserves other policies and bindings. The handler reuses the existing reader and reserved project identity, validates folders and access, and enrolls the binding. Prepare provider resources or membership through the existing #62 flow when the reader cannot access them. Provider credentials remain in their existing private files.

The supervised Bridge loads the staged targets at startup. Use the existing lifecycle with its idle Job and recovery checks to activate a different target. Removing the approval or its project entry revokes administrative access immediately. Changing the approval ID invalidates queued execution and continuation under the old ID. An authorized caller can still reconcile the exact original target if its staged scope is identical. To revoke a provisioned workspace operation or notification scope, remove the corresponding live grant or scope as well as any still-pending approval. Keep the current approval in place for routine continuation of an unchanged scope.

## Browser operation

1. Use `remote_wsl_status(project)` for the canonical registry entry, local identity, Git version, scoped GitHub access, effective grants and loaded profile bindings. If selected, it checks Infisical with the existing reader and shows the configured Resend scope. Values, addresses and provider metadata remain private. An identity verified for one repository describes that repository only.
2. Use `preview_remote_wsl(project, request_key)` to see the script ID, SHA-256, target alias, authorized effects and operation digest. With explicit PM authorization for that operation, call `submit_remote_wsl` with the alias, same request key, script, script digest and operation digest. A request key identifies one Job. One local approval permits one initial submission for its staged scope. OAuth expiry before dispatch or a revoked approval blocks execution. The existing worker and lifecycle lock serialize changes.
3. Observe the existing Job through `get_job_status`, `get_job_evidence` or the ordinary short `wait_job`. Use `cancel_job` while queued. The existing Resend sender observes terminal events for currently authorized and scoped Jobs. `remote_wsl_status(project, job_id)` reports per-event notification receipts for the authorized internal scope. It distinguishes absent, pending, accepted, failed and uncertain. Provider acceptance leaves inbox receipt unobserved.
4. After an unsuccessful Job, call `reconcile_remote_wsl(job_id)` to record its local target state under the existing exclusive worker and lifecycle locks. The Job records whether it stopped before effects, after verified partial effects, or with an unconfirmed write. Reconciliation compares the exact recorded targets, including the Infisical binding and the Resend cutoff, and preserves the terminal state and notification receipts. An unreadable target leaves the effect pending. Caller-only Job diagnostics report the aggregate pending effects. A pending write blocks another mutation for that project and maintenance that would replace the recovery code. Other projects and Jobs can continue.
5. When reconciliation permits continuation and the PM explicitly requests it, pass `continue_from=job_id` and a new request key to both preview and submit. The same staged authority and reviewed handler remain in force. Each reconciled Job permits one such continuation, and the same continuation key returns the same Job. Execution rechecks exact recorded targets and skips satisfied steps. A removed or different grant, notification scope, or binding is never restored by continuation.

Service update and rollback use the [existing Browser maintenance tools](README.md#browser-maintenance-opt-in). This handler stays within the running Bridge. A lost host or tunnel requires the existing local recovery path. A rollback to a runtime that predates the scoped metadata requires an operator to review the private Infisical policy map and Resend scope cutoffs for compatibility. Preserve notification receipts and cutoffs to avoid historical resends.

If the recorded target differs, the Bridge retains the reconciliation and disables continuation. A write followed by removal and a write that never landed can both leave the same live state, so recovery requires an operator to inspect the private evidence. Older interrupted Infisical Jobs without an exact binding commitment also require private recovery. The Bridge preserves those records and pending uncertainty.

## Verification scope

Automated coverage uses synthetic configuration and provider responses, real local Git for the project path and the existing durable database. Review and CI precede dogfood. First verify installation opt-in and sanitized diagnostics from Browser without selecting a repository. Then verify authorized existing provider resources and receipts, and use an operator-authorized project only for project enrollment acceptance. Reuse the existing maintenance readiness and Job evidence, including for revocation checks. Preserve existing builds, signing, uploads and deliveries.
