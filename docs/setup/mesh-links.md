# Give two of your own computers a separate discovery key

[Русский](mesh-links.ru.md) · [Device groups](mesh-groups.md) · [Desktop and relay](mesh-group-lan.md) · [LAN settings](mesh-lan.md)

On `feature/dynamic-mesh`, use `mesh link` to prepare **one directed
pair** with explicit consent on both PCs. A client looks for a particular
relay. The dispatcher checks the group, prepares a delivery document and
confirms the receipt. Only the two endpoints have the discovery key.

> These commands work with local files. You carry the documents.
> Confirmation leaves listeners, discovery traffic and task permissions
> unchanged. Manual `mesh lan-key` settings remain separate.

After both computers show `ready`, you can [enable discovery for this
hop](mesh-group-lan.md). Select the group, interface and full route on
each PC.

## Before you start

* Two of the same owner's computers in an [active group](mesh-groups.md)
  named `home`. Here `pc_desk` is a `worker` and `pc_mini` has the
  `relay` role. Replace these examples with the IDs from the invitation.
  A controller still needs a separate relay role to act as a relay.
* [Mutually verified certificates](mesh.md) matching both fingerprints
  in the group. Keep private keys, credentials and databases in place.
* A private folder called `exchange` in the user's profile on each machine.
  Follow the [file transfer rules](mesh-groups.md). Use a new name for
  each output file.

```mermaid
sequenceDiagram
    participant C as Client
    participant D as Dispatcher
    participant R as Relay
    C->>C: Client consent
    R->>C: Relay consent
    C->>D: Both consents and encrypted key
    D->>R: Verified delivery
    R->>D: Signed receipt
    D->>C: Confirmation
    D->>R: Same confirmation
```

## From consent to confirmation

Run the first command on the **client** and the second on the **relay**.
The ID after `home` names the other PC. `--as` describes this computer.

```console
acpgw mesh link agree home pc_mini --as client --out exchange/desk.ok
acpgw mesh link agree home pc_desk --as relay --out exchange/mini.ok
```

Send `mini.ok` to the client. On the client, create an envelope.
It reads the client's own consent from its local journal.
Give only `pair.box` to the dispatcher.

```console
acpgw mesh link seal home exchange/mini.ok --out exchange/pair.box
```

On the dispatcher verify both pairings and consents. Send `pair.ticket`
to the relay.

```console
acpgw mesh link forward home exchange/pair.box --out exchange/pair.ticket
```

On the relay acknowledge delivery. This produces a receipt only after
the relay opens the envelope successfully. Return it to the dispatcher.

```console
acpgw mesh link receive home exchange/pair.ticket --out exchange/pair.receipt
```

On the dispatcher verify the receipt. Send the same `pair.final` to both PCs.

```console
acpgw mesh link confirm home exchange/pair.receipt --out exchange/pair.final
```

Apply the result on each PC. Then check status on the client and the
relay respectively.

```console
acpgw mesh link apply home exchange/pair.final
acpgw mesh link status home pc_mini --lang en
acpgw mesh link status home pc_desk --json
```

| State | What has been confirmed |
|---|---|
| `agreed` | One endpoint recorded its choice. |
| `sent` | The client saved the envelope. You still need to deliver it. |
| `forwarded` | The dispatcher prepared a document for the relay. |
| `received` | The relay opened the envelope and saved a receipt. |
| `confirmed` | The dispatcher verified the receipt for this delivery. |
| `ready` | This PC applied the confirmation. Check the other PC separately. |
| `revoked` | Local consent has been withdrawn. |

## Missing files, new addresses and lost devices

* If a file gets lost, recover the most recent saved document into a new
  file. The first example below runs on the relay and the second on the
  dispatcher. On the dispatcher give the client ID followed by `--to`
  and the relay ID. A copy cannot create a fresh key or extend the term.
* A new IP address leaves consent unchanged. IDs, the group revision
  and both certificate fingerprints must still match.
* To stop locally, withdraw consent on this PC. To close membership
  everywhere else, [deliver the group retirement](mesh-groups.md).
  Also revoke the pairing of a lost device. An offline PC relies on
  its local deadline until it receives the retirement.

```console
acpgw mesh link export home pc_desk --out exchange/local.copy
acpgw mesh link export home pc_desk --to pc_mini --out exchange/issuer.copy
acpgw mesh link revoke home pc_mini
```

A pair can receive one key per group revision. Agree on a new revision
to change the key or direction. Finding a missing peer certificate closes
the pair locally. Group and task journals are separate. The first saved
consent or forwarding operation upgrades the **local group journal**
to version 2. Earlier builds cannot open it. It holds up to 128 pairs,
including withdrawals until the revision changes. Keep the journal intact.
Restoring an older copy to issue a key again is unsafe.
