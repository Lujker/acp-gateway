# Set up a group of your own computers

[Русский](mesh-groups.ru.md) · [Discovery key](mesh-links.md) · [Routes](mesh.md) · [LAN discovery](mesh-lan.md) · [Diagnostics](diagnostics.md)

On `feature/dynamic-mesh` you can **agree on members and roles** across
computers paired to one owner. The result is local. The `mesh group`
commands leave listeners, discovery, routes and task permissions unchanged.
You carry the files between participants.

In this example a desk PC is a worker and a laptop is its controller.
The laptop has no viewing role. At the end you can check both combinations
even while the dispatcher is unavailable.

```mermaid
sequenceDiagram
    participant A as Desk PC
    participant D as Dispatcher
    participant B as Laptop
    A->>D: Desk registration
    B->>D: Laptop registration
    D->>A: Roster v1 and deadlines
    D->>B: Same document
    Note over A,B: Owner compares the code independently and reviews all roles on both screens
    A->>D: Signed desk approval
    B->>D: Signed laptop approval
    D->>D: Check both pairings again
    D->>A: Final roster v1
    D->>B: Final roster v1
    Note over A,B: Each PC applies the final document before the confirmation deadline
```

## Prepare three folders

Use a **separate private local** `exchange` folder on each machine,
under the owner's profile. On Linux use mode `700` for the directory
and `600` for files. The parent must be owned by you and writable only
by you. On Windows limit file access to the owner, Administrators and
SYSTEM. Network folders, links, multiple names for one file and overwrites
are rejected. Move copies through a secure channel without changing the
bytes. Use new file names each time. Keep rosters, screenshots and JSON private.

Both computers need [completed pairing](connector-pairing.md), a saved
`wss://` address and a current mesh certificate matching the paired computer
ID. Check `acpgw mesh show` first. See the [routes guide](mesh.md)
to create a certificate for a new installation. A distinct `leaf_id`
alias cannot stand in for the paired ID here. The dispatcher needs an
initialized database of the matching version. Make a compatible backup
before normal startup of this branch, which upgrades the dispatcher to schema 18.

These examples use the default profile on each machine. For another one,
insert `--config PATH` immediately after `acpgw`.

## 1. Ask for an invitation

Run the first command on the desk PC and the second on the laptop.
Send the two files **only to your own dispatcher**. Each contains proof
that the paired device registered these public keys. Private keys and
credentials stay in place.

```console
acpgw mesh group identity --out exchange/desk.reg
acpgw mesh group identity --out exchange/laptop.reg
```

On the dispatcher propose a group called `home` for one hour.
List 2 to 16 computers and specify each role explicitly.

```console
acpgw mesh group invite home --member exchange/desk.reg worker --member exchange/laptop.reg controller --ttl 3600 --out exchange/home.invite --lang en
```

Send the same `home.invite` to both PCs. You have **up to ten minutes**
from issue to complete the whole exchange, including application on each
PC. A shorter group term also shortens that window.

## 2. Compare the devices

On both computers check each ID, TLS fingerprint, signing key, pairing
generation, role and deadline in UTC. The QR option requires a terminal.

```console
acpgw mesh group inspect exchange/home.invite --lang en
acpgw mesh group inspect exchange/home.invite --qr --lang en
```

Compare all 64 characters of the code with the owner's dispatcher display
through an independent channel. The signature inside the file alone cannot
establish who issued it. The QR contains `ACP-GROUP-V1:` followed by the
same code in uppercase. Scanning it confers no permissions.
Replace `CODE` with just the 64 characters, without the prefix.
Stop if the codes differ.

On the desk PC accept the worker role. On the laptop accept the controller
role with a local half-hour limit. Send both responses to the dispatcher.

```console
acpgw mesh group accept exchange/home.invite --compare CODE --roles worker --out exchange/desk.vote
acpgw mesh group accept exchange/home.invite --compare CODE --roles controller --ttl 1800 --out exchange/laptop.vote
```

If the code matches but the roster is wrong, you can send a signed refusal
instead. Return it to the dispatcher to process with `finish`. A single
refusal ends this revision. The dispatcher needs every approval to issue a grant.

```console
acpgw mesh group decline exchange/home.invite --compare CODE --out exchange/no.vote
```

## 3. Apply the result

On the dispatcher collect one response from each member.

```console
acpgw mesh group finish home --vote exchange/desk.vote --vote exchange/laptop.vote --out exchange/home.grant
```

Copy the result to both PCs and run these commands on each.

```console
acpgw mesh group apply exchange/home.grant
acpgw mesh group status home --lang en
```

`approved` means the local response was recorded. After application
you should see `active`. The local term starts at approval and cannot exceed
the group deadline. The default is one hour and the maximum is one day.
Wall time and elapsed time both count. Clock problems can end membership
earlier. A copy cannot extend it.

## 4. Check compatibility offline

On the laptop replace `pc_desk` with the desk PC's ID from the invitation.
For the reverse viewpoint use `--incoming` on the desk PC with the laptop ID.

```console
acpgw mesh group check home pc_desk request --json
acpgw mesh group check home pc_desk view --json
acpgw mesh group check home pc_laptop request --incoming --json
```

Expect `"compatible": true` for the request and `false` for viewing.
This checks local roles only. It cannot confirm reachability, current
consent on the other PC or permission to perform an action. Missing or
unreliable information also yields `false`.

| Check | Sender | Receiver |
|---|---|---|
| `request` | `controller` | `worker` |
| `view` | `viewer` | `worker` |
| `carry` | `worker` | `custodian` |
| `transit` | Any member | `relay` |

For several roles use a comma-separated list without spaces, such as
`controller,viewer`, both when inviting and accepting. A `relay_only`
machine can only accept `relay`. The issuer manages the group separately.
All commands accept `--json`, with times in Unix seconds. QR output
is only available in a text terminal.

## Recover or close a group

| Situation | Action |
|---|---|
| Lost response or grant file | Use `export` with a fresh file name. It retrieves the saved document if still available. You do not need to vote again. |
| New IP address | Addresses are outside the roster. Your existing [discovery settings](mesh-lan.md) still govern reconnection. |
| Changed pairing or certificate | Check the pairing, register again and issue a new invitation. Every member must agree to the new revision. |
| Immediate exit on one PC | Run `leave`. The others learn of a group retirement when they receive the dispatcher's document. |
| Lost computer | Also revoke its pairing. Run `retire` on the dispatcher. Deliver the result to the remaining members and run `apply` on each. |

The first command recovers the member's local copy. The second runs
on the dispatcher to recover the latest available issuer document.

```console
acpgw mesh group export home --out exchange/member.copy
acpgw mesh group export home --issuer --out exchange/issuer.copy
```

Local exit and group retirement are independent. In this example the
second command runs on the dispatcher and the third on remaining PCs.

```console
acpgw mesh group leave home
acpgw mesh group retire home --out exchange/home.stop
acpgw mesh group apply exchange/home.stop
```

An offline PC cannot see a retirement immediately. Its local limit still
applies until the document arrives. Issuing another invitation also leaves
offline copies untouched. To close membership, distribute the retirement
first. An old grant cannot restore access after local exit or receipt
of a retirement. Keep the `groups` directory with its keys and decision
history. Each profile can hold 64 records, including closed ones.
After restoring an entire machine or rolling back both the journal and
its companion file together, treat local decisions as stale. Check pairings
and agree on a new revision with the owner.
Revoke manual pairs, task permissions and discovery keys separately.
