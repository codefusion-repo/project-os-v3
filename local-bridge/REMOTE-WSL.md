# Remote WSL enrollment and verification

[#82](https://github.com/codefusion-repo/project-os-v3/issues/82) adds a candidate to the existing supervised, multi-project Local Bridge on dedicated WSL2. The operator must opt in locally against the reviewed installation. Browser uses the existing OAuth subject and Jobs. [#64](https://github.com/codefusion-repo/project-os-v3/issues/64) will incorporate this setup and its diagnostics in the unified enrollment UI.

## Operator preparation

- Use the existing unprivileged Bridge, private state, HTTPS, tunnel, GitHub reader and multi-project registry. Prepare the selected existing checkout and its ignored project configuration through the [project enrollment contract](README.md#enroll-another-registered-repository). The repository ID must match the dedicated GitHub reader. The Bridge reuses the Git and GitHub CLI available on the supervised Linux path and checks Git's version and actual repository access.
- Prepare any selected toolchain or execution profile in the existing private workspace execution binding. An owner must resolve missing binaries, credentials, provider membership, profile definitions or a legacy registry migration. The handler reports the affected prerequisite. Browser parameters contain no commands, paths, provider destinations or credential values.
- Review the installed Bridge SHA and the SHA-256 of the reviewed [enrollment handler](src/project_os_bridge/wsl_enrollment_v1.py). Stage an owner-private regular `state/remote-wsl-operations.json` with the following shape. The example uses synthetic values. Generate a fresh random 32-hex approval ID for every operator authorization. Keep the file and each approval ID private.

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

The supervised Bridge loads the staged targets at startup. An operator can rotate only the approval ID for the identical target without a restart. Use the existing lifecycle with its idle Job and recovery checks to activate a different target. Remove the approval or its project entry to revoke administrative access immediately. To revoke a provisioned workspace operation or notification scope, remove the corresponding live grant or scope as well as any still-pending approval. Keep the original approval in place until any required read-only reconciliation has been recorded, or have the operator reconcile privately.

## Browser operation

1. Use `remote_wsl_status(project)` for the canonical registry entry, local identity, Git version, scoped GitHub access, effective grants and loaded profile bindings. If selected, it checks Infisical with the existing reader and shows the configured Resend scope. Values, addresses and provider metadata remain private. An identity verified for one repository describes that repository only.
2. Use `preview_remote_wsl(project, request_key)` to see the script ID, SHA-256, target alias, authorized effects and operation digest. Get explicit authorization for that exact operation, or use the matching authorization already given by the operator. Call `submit_remote_wsl` with the alias, same request key, script, script digest and operation digest. A request key identifies one Job. One local approval ID permits one submission, including cancellation. OAuth expiry before dispatch or a revoked approval blocks execution. The existing worker and lifecycle lock serialize changes.
3. Observe the existing Job through `get_job_status`, `get_job_evidence` or the ordinary short `wait_job`. Use `cancel_job` while queued. The existing Resend sender observes terminal events for currently authorized and scoped Jobs. `remote_wsl_status(project, job_id)` reports per-event notification receipts for the authorized internal scope. It distinguishes absent, pending, accepted, failed and uncertain. Provider acceptance leaves inbox receipt unobserved.
4. After interruption or an unconfirmed error, call `reconcile_remote_wsl(job_id)` to record the original Job's local target state under the existing exclusive worker and lifecycle locks. Reconciliation reads the selected targets and preserves the original terminal state. It performs no provider writes or notification sends. Review the recorded state, preserve satisfied bindings, and stage a fresh operator approval for any remaining changes. A new request key cannot replay a consumed approval. Reconcile the original approval before replacing it. Keep the existing private transaction evidence if local recovery is required.

Service update and rollback use the [existing Browser maintenance tools](README.md#browser-maintenance-opt-in). This handler stays within the running Bridge. A lost host or tunnel requires the existing local recovery path. A rollback to a runtime that predates the scoped metadata requires an operator to review the private Infisical policy map and Resend scope cutoffs for compatibility. Preserve notification receipts and cutoffs to avoid historical resends.

## Verification scope

Automated coverage uses real local Git and the durable database with synthetic configuration and provider responses. Review and CI precede dogfood. The remaining live check uses a disposable operator-authorized project inside the existing WSL instance. Verify registration, effective grants, an existing Infisical binding, notification scope and already-recorded Job receipts from Browser. Verify lifecycle readiness through the existing maintenance evidence and test revocation without repeating a build, signing step, upload or delivery.
