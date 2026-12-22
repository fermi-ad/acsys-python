# ACL migration handoff

This is a reference for future Python work, not a feature of the GraphQL preview.

Start with Rich Neswold's [ACL migration branch in extapi-acsys](https://github.com/fermi-ad/extapi-acsys/tree/acl-migration). The backend team maintains the [living plan](https://github.com/fermi-ad/extapi-acsys/blob/acl-migration/docs/acl-migration/PLAN.md), [command inventory](https://github.com/fermi-ad/extapi-acsys/blob/acl-migration/docs/acl-migration/COMMANDS.md) and [per-command notes](https://github.com/fermi-ad/extapi-acsys/tree/acl-migration/docs/acl-migration/commands). The [revision reviewed for this handoff](https://github.com/fermi-ad/extapi-acsys/tree/9406b5f1688bf31a2a4317b907b492ef431b0c4f/docs/acl-migration) records a proposal, not a deployed schema.

## Before mapping a command

1. Obtain `ul_acl/intro_acl.cpp` from CVS MECCA, as Rich advised. Verify the revision of any existing local copy against CVS. Record the revision used for each parity review. The backend plan names a 25,376-line copy. The MECCA export inspected during this handoff had 24,946 lines. These counts do not identify a revision or establish which copy is newer. Confirm the CVS revision with Rich before using either as the reference.
2. Read the full help entry, not just the one-line index. The first inventory used lines 1 through 4627; it points to detailed help from line 4635 in that copy. Locate entries by name if line numbers differ. Check options, defaults, units, timestamps and errors against the legacy implementation.
3. Compare the upstream command notes with the actual deployed query and subscription schema. The plan proposes a shared `device` shape with backend routing. Do not assume a proposed field exists or that today's `acceleratorData` interface has already changed.
4. Write an offline parity example that captures what the Python caller needs. Keep accelerator semantics in the service. Use Python primitives for files, control flow and other language features rather than recreating the ACL interpreter. Record unresolved backend requirements in the [backend contract](backend-contract.md).
