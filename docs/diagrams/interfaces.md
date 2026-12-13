# Interfaces (internal block)

A SysML internal block diagram of one instance, drawn as a Mermaid flowchart. Hexagons
are the instance's ports (the CLI and the GUI), cylinders are stores, and a link label
names the item that flows or the port operation it goes through. Prose:
[spec.md › Architecture](../spec.md#architecture),
[spec.md › Operations and security](../spec.md#operations-and-security),
[agent-security.md](../agent-security.md).

The red dashed boundary is the **untrusted-input zone**. Photos, mail and agent output
can only create staged items or LLM tasks there (SC-15), and every output that crosses
it is checked against a schema. Books reach the catalogue only through `ingest()`:
auto-accepted by rule, or accepted by a person. The one exception is a verified reply
to a report, which may resolve only the items that report asked about.

```mermaid
flowchart TB
  person(["Person"])
  agent(["Agent session<br/>skill + interactive LLM provider"])
  timer(["Timer<br/>weekly run"])
  photo[/"Shelf photo"/]
  mailbox[("Mailbox<br/>FeedSource")]

  subgraph inst["Instance «block»: one host, no network listener"]
    direction LR
    cli{{"CLI port<br/>--json · exit codes"}}
    gui{{"GUI port<br/>presenters → worker"}}

    subgraph zone["Untrusted-input zone: may only stage or queue"]
      direction TB
      feeds["Feeds<br/>receipt first · verify sender · route"]
      vision["Vision prep<br/>normalise · segment or tile<br/>Segmenter · TextReader"]
      queue[("llm_tasks<br/>lease · dedupe_key")]
      check{"Schema check<br/>schema/llm/&lt;kind&gt;<br/>schema/cli/stage-add"}
      staging[("ingest_items<br/>ingest() → accept or stage")]
    end

    catalogue[("Catalogue<br/>works · editions · copies<br/>authors · publishers · locations · tags")]
    events[("events<br/>append-only")]
    reports["Reports<br/>numbered items"]
    snapshot["PublicSnapshot<br/>policy allow-list"]
  end

  sources["Book sources<br/>BookProvider: Open Library, Google Books"]
  notifiers["Notifier<br/>jmap · file · gui"]
  dest[("/instances/&lt;slug&gt;/")]
  viewer["Viewer<br/>merges every instance"]

  person --> gui
  person --> cli
  agent -->|"context · vision prep · stage · tasks"| cli
  timer -->|"run"| cli

  photo -->|"image"| vision
  mailbox -->|"fetch → Envelope"| feeds
  feeds -->|"ack after commit"| mailbox

  cli --> feeds
  cli --> vision
  feeds -->|"ISBN lines · stage-add JSON<br/>report reply: resolve asked items only"| staging
  feeds -->|"parse_text · read_regions"| queue
  vision -->|"read_regions · read_tile"| queue
  queue <-->|"tasks next: claim<br/>tasks submit: output"| cli
  cli -->|"task output · stage add --batch"| check
  check -->|"applier, same transaction"| staging

  staging <-->|"lookup_isbn · search → Candidate"| sources
  staging -->|"accept: rule met, or a person's answer"| catalogue
  cli -->|"stage resolve · confirm · reject"| staging
  gui -->|"review keys · resolve · reject"| staging
  cli -->|"catalogue commands"| catalogue
  gui -->|"edit · move · tag · merge"| catalogue

  zone -.->|"app.log"| events
  catalogue -.->|"app.log"| events
  events -.->|"changed since last report"| reports
  events -.->|"poll every 3 s"| gui
  reports -->|"send(report)"| notifiers

  catalogue --> snapshot
  snapshot -->|"Publisher.render · Target.push<br/>opt-in"| dest
  dest --> viewer
  others[("Other instances'<br/>artefacts")] --> viewer

  style zone stroke:#c0392b,stroke-width:2px,stroke-dasharray:6 4
  classDef port fill:#eef,stroke:#446
  class cli,gui port
```

**Rules the boundary enforces** (in the core, not the agent):

| Rule | Where |
| --- | --- |
| Feed input only stages or queues (SC-15) | `feeds.process` |
| A receipt is written before any work, and the feed is acked only after commit (SC-12) | `feeds.process`, `FeedSource.ack` |
| Task output is rejected unless it matches its schema exactly | `tasks.submit` |
| `stage add --batch` input matches `schema/cli/stage-add.json` | `staging.add_batch` |
| Every change is logged with actor and source (SC-23) | `App.log`, SQLite triggers |
| Private data never leaves except through the allow-listed snapshot (SC-17) | `publish.snapshot` |

The agent-side controls (command allow-lists, a headless sandbox) are in
[agent-security.md](../agent-security.md).
