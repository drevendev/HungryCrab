# Action Crabbing in 0.6.16

Use this route for a named public GitHub pair when you want Codex to review
a menu without cloning the prey. Say, for example:

> Use the eat skill in Action Crabbing mode. Compare PREY against this
> project's committed HEAD. Look for an installation check our CI lacks.
> Show the evidence, rejected leads and up to three recommendations. Dry-run only.

The invoking session resolves the pins, invokes the transport once and judges
the returned candidates. The analysis job has read-only repository access.
It runs trusted Crab scripts, with no model or publication credentials.
For the existing local CLI and reusable workflow see [Feeder](feeder.md).

## Before ordering

- Use the full Hungry Crab plugin with the [eat skill](../skills/eat/SKILL.md),
  Python 3.11+ and an authenticated GitHub CLI. A standalone copy of SKILL.md
  lacks the transport. Local analysis dependencies and a prey cache are unnecessary.
- This first profile uses the workflow in `drevendev/HungryCrab`. The caller
  needs permission to dispatch it and read its artifacts. Users without dispatch
  permission cannot use this deployment. Never send tokens as inputs.
- Only use public repositories and public evidence. Both names and full SHAs,
  the result and run metadata may be visible to others. Keep the receiving goal
  in Codex. The order excludes unpublished changes. Check for local edits and
  review the selected maw commit before sending it.
- Pin the tool to the reviewed release commit behind `v0.6.16`. Resolve the
  annotated tag to its commit, then check it against the release record. Never
  use an untrusted artifact's suggested revision. The pinned workflow checks
  its own revision again before acquisition.

## First order and recovery

The [skill reference](../skills/eat/references/action-crabbing.md) includes
the exact start and resume syntax. The host writes an exclusive order file
before sending the request. Save its printed hash independently. Waiting,
polling and validation use a bounded Python process. The host downloads the
single ZIP into memory, checks its provider digest and the producer's file
receipt and reads one JSON member without extracting a tree. A second job
records the upload ID and hashes in the provider's attempt-specific job list.
Only a verified review document is written to the new output path.

| If you see | Response |
| --- | --- |
| Missing access, unknown snapshot, private input or moved producer | Stop and inspect the original order and visibility. Do not push or change the pair implicitly. |
| Interrupted or uncertain dispatch | Use resume with the original order, pins and hash within the investigation window. It only reads provider state. |
| Duplicate, rerun, failure, cancellation, timeout or corrupt artifact | Retain IDs and the reason. No unverified menu, automatic replacement or local fallback. |
| Complete empty result | Record zero candidates and the hidden count. No issue is required. |
| Missing source, rights or receiving evidence | Keep the candidate on hold. An unreviewed lead is never an approved change. |

The producer keeps the artifact for seven days subject to repository policy.
The transport's 45-minute admission window includes queue time. After expiry
keep prior observations and seek a new explicit order if needed. Cancelling
the local wait does not cancel the provider run. Check the original run URL.
To roll back, restore the previous plugin and use its documented local or
Feeder workflow only on an explicit separate request.

## Fixed limits and evidence

One immutable public pair, one dispatch attempt, no follow-up requests. The
worker admits a 32 KiB order, at most 12 REST attempts and Git fetches combined,
300 MiB of relayed Git traffic, a 1 GiB acquisition volume and a 20-minute job.
Each root is limited to 20,000 entries, 48 levels, 5,000 trees, 8 MiB of tree
bytes and 192 MiB of file bytes. A single Git read is bounded to 8 MiB.
Only portable regular-file trees are supported. Symlinks, submodules, path
aliases, nonportable names and cache-backed ledgers stop the order. The
committed ledger limit is 4 MiB. The result has one JSON file up to 7 MiB
inside an archive up to 8 MiB.

Read `result.pages.gap` and `result.pages.menu` progressively. The full visible
list lives in `result.candidates`. The review profile includes coverage, control
identities, source links, notice links, licensing signals and observed resource
use. It excludes source text, full raw miner outputs, history, wiki, live issues
and pending-work verification. A file range or navigation link is a lead.
Verify its relevance before recommending a change. Check actual receiving
behavior, pending work and drift locally. No transfer, independent review,
issue publication or PR authorization follows from a card.

For a failed order, inspect the producer log for a public stage, side and
reason. For example, a snapshot refusal may report an unsupported file mode,
nonportable path or capture limit. These are admission outcomes. Keep the
order on hold and exclude it from the card denominator. Raw errors stay private.

[Release scope](releases/0.6.16-scope.md) · [B20 baseline](experiments/0.6.15-b20.json)

## Reading the evidence

Read all visible cards and run the [offline completeness check](../skills/eat/references/action-crabbing.md#full-review-for-result-version-5).
Use a matched producer and plugin. Earlier receipts retain the earlier schema.
Version 5 retains counts before filtering, redacted category and reason groups,
the original rank, typed source and receiving observations, and a proposed
check. An empty inventory may follow suppression, shared checks alone, or no
candidates. Failed admission yields no completed inventory. Missing channels
cannot support a claim of absence.

The `probes` counters cover the 22 possible paired checks before policy
filtering. Check `withheld` separately. A skipped file leaves the corresponding
side incomplete when a signal is missing. Build calls and wrappers, installer
arguments and two or four observed distribution pairs are lexical clues.
Four observed pairs suppress the generic suggestion without establishing
runtime success. A declared worker package, a wrapper, configured flags and
direct parallel execution have separate labels. A wrapper alone earns no
parallelism claim. The job summary links matrix values and recognized test
steps, including conditional steps, when the workflow mapping is unambiguous.
A supported literal include can yield OS/runtime pairs even when general
matrix cardinality remains unknown.

The first eleven operation pairs extend the original seven. They cover publication
of files, subprocess deadlines, path patterns, process locks, command
directories, distribution checks, test timing data, URL components, CSV
dialects, tabular output and Git ranges. Only observed operations on both
sides produce these cards. The first receiving observation identifies the
primary operation. A release, member listing or history call in the same file may
help interpret it. File proximity alone does not establish a data flow.
The host checks role, signal, file and line bindings before review.

Version 5 adds archive member rules, diff fragments and separate child pipes.
The history and diff check now needs common range endpoints. A history with
an explicit count cap has a separate overflow check. A local URL check
needs a local consumer. An assembled table row can take priority over a plain
row. None of these observations proves the proposed test is missing.

Use the host reviewer's `--matrix` mode to distinguish unsupported families
outside the current check inventory from incomplete or unmatched observations
inside it. If even one operation was suppressed, only visible checks are named
to prevent identification by subtraction. Counts still cover the whole inventory.
Architecture cards report named, selected, resolved and usable hub counts.
Here resolved means present in the admitted inventory and usable means a safe
link reached the reviewer. A partial set remains on hold.

The definitions field distinguishes an unseen root Action from an unresolved
descriptor, ambiguous duplicates, an unsupported runtime or a composite
definition. Only recognized literal commands yield distribution signals.
A definition alone establishes neither execution nor coverage. Go and
JavaScript checks cover narrow field and URL patterns only. The offline
reviewer retains separate rules for versions 2, 3 and 4.

The first card link in a role is written in full. An identical later link uses
`s` (source) or `r` (receiver) followed by the SHA-256 of that canonical object.
A reference cannot introduce a link. The host checks both bounds and the raw
result digest before showing an expanded view. A repeated receiving label in
the menu points back to its first URL. Each available source stays directly
clickable. Keep every page together.

Observations are bounded lexical matches. Each role inspects at most 1,536
eligible Python, Go, JavaScript, Action, workflow and config files, 256 KiB each and 12 MiB
in total. The index reports skips, keeps up to three files per signal and
does not return source text. Expressions, aliases, indirect calls, unsupported
languages and unrecognized layouts can escape detection. Check line relevance
and the actual receiving contract. A probe is a hypothesis, including when
both sides have a similar mechanism. Matrix facts report literal combinations
only when supported. A null value means unknown. A job index starts at one.
Review status concerns licence evidence. All transfers remain held.

## 0.6.12 hosted controls on 2026-12-14

The implementation at [3198941](https://github.com/drevendev/HungryCrab/commit/3198941a56279bb7941511b9a59beccae2eda672)
processed these public Hungry Crab pairs. Each run used five provider attempts,
zero model calls and attempt one. The local Windows transport received the same
verified evidence as the hosted consumers for the first two orders.

| Prey → maw | Producer | Artifact | Result | Isolated Linux and Windows readback |
| --- | --- | --- | --- | --- |
| 7f04307 → 865fff1 | [49245083246](https://github.com/drevendev/HungryCrab/actions/runs/49245083246) | 16730853475 | 13 candidates, three missing links | [49245208998](https://github.com/drevendev/HungryCrab/actions/runs/49245208998) |
| 865fff1 → 865fff1 | [49245077872](https://github.com/drevendev/HungryCrab/actions/runs/49245077872) | 16731655123 | Complete, zero candidates | [49245205623](https://github.com/drevendev/HungryCrab/actions/runs/49245205623) |
| 6a01eb9 → 3198941 | [49245303778](https://github.com/drevendev/HungryCrab/actions/runs/49245303778) | 16731780768 | One raw architecture lead, 819 maw files accounted for | Local Windows readback only |

For the first control use [the scaffold](https://github.com/drevendev/HungryCrab/commit/7f043073f570f8bc423fc16d50b9429277fcc7a4)
as prey and the [original documentation tree](https://github.com/drevendev/HungryCrab/commit/865fff19d57c472e229a264b3e070ff027dad22e)
as maw. The [CI file](https://github.com/drevendev/HungryCrab/blob/7f043073f570f8bc423fc16d50b9429277fcc7a4/.github/workflows/ci.yml#L1-L60)
supports `crab:ci:ci.workflows`. A historical issue draft could propose a
read-only CI workflow, with a successful test job on a normal change and a
failed check on an intentionally broken one. Those probes were not run.
Reject this lead for today's maw because CI already exists. The first run
also identified missing README, licence and ignore-file links. The release
adds admitted file witnesses and regression coverage for those three rules.

These are mechanical checks on exposed inputs. They confer no acceptance
credit in the later effectiveness study.
