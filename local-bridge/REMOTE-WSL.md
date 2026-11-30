# Remote WSL enrollment and verification

[#82](https://github.com/codefusion-repo/project-os-v3/issues/82) adds a candidate to the existing supervised, multi-project Local Bridge on dedicated WSL2. The operator must opt in locally against the reviewed installation. Browser uses the existing OAuth subject and Jobs. [#64](https://github.com/codefusion-repo/project-os-v3/issues/64) will incorporate this setup and its diagnostics in the unified enrollment UI.

## Operator preparation

- Use the existing unprivileged Bridge, private state, HTTPS, tunnel, GitHub reader and multi-project registry. Prepare the selected existing checkout and its ignored project configuration through the [project enrollment contract](README.md#enroll-another-registered-repository). The repository ID must match the dedicated GitHub reader. The Bridge reuses the Git and GitHub CLI available on the supervised Linux path and checks Git's version and actual repository access.
- Prepare any selected toolchain or execution profile in the existing private workspace execution binding. An owner must resolve missing binaries, credentials, provider membership, profile definitions or a legacy registry migration. The handler reports the affected prerequisite. Browser parameters contain no commands, paths, provider destinations or credential values.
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

Automated coverage uses real local Git and the durable database with synthetic configuration and provider responses. Review and CI precede dogfood. The remaining live check uses a disposable operator-authorized project inside the existing WSL instance. Verify registration, effective grants, an existing Infisical binding, notification scope and already-recorded Job receipts from Browser. Verify lifecycle readiness through the existing maintenance evidence and test revocation without repeating a build, signing step, upload or delivery.
