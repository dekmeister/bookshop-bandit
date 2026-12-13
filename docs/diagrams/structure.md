# Structure (block definition)

SysML block definition diagrams, drawn as Mermaid class diagrams. A block is a class.
`*--` is composition (a part of), `..|>` is realisation (implements a port) and `..>` is
a dependency (uses). Prose: [spec.md › Architecture](../spec.md#architecture).

## System and packages

The three packages of the uv workspace and the actors that drive them. All logic is
in core. The CLI and the GUI are peers over the same services, and every GUI action
has a CLI equivalent (SC-20).

```mermaid
classDiagram
  direction TB

  class Agent {
    <<actor>>
    Claude Code skill session
  }
  class Person {
    <<actor>>
  }
  class Timer {
    <<actor>>
    systemd user timer, weekly
  }

  class CLI {
    <<package bookshop-bandit>>
    Typer commands, thin wrappers
    json envelope on stdout, logs on stderr
    exit codes 0 ok, 2 usage, 3 staged, 4 not found, 5 provider, 6 lock
  }

  class GUI {
    <<package bookshop-bandit-gui>>
    PySide6, Model-View-Presenter
  }
  class Presenter {
    pure Python, one per screen
    on_x() marked action or navigation
  }
  class ScreenView {
    <<interface>>
    Protocol per screen
  }
  class QtView {
    passive PySide6 widget
  }
  class Runner {
    single worker thread
    writes and lookups
  }

  class Core {
    <<package bookshop-bandit-core>>
    domain, storage, services, ports, schemas
  }
  class App {
    root, config, actor, source
    write() file lock + BEGIN IMMEDIATE, re-entrant
    log(event) append-only
  }
  class Services {
    catalogue, locations, tags
    staging: ingest(), resolve(), confirm(), recheck()
    tasks: enqueue(), claim(), submit()
    vision: prep()
    feeds: process(), release()
    reports, publish(), merge(), context(), run()
  }
  class PluginRegistry {
    BUILTIN + entry points
    load(group, name)
  }
  class Schemas {
    schema/cli, schema/llm, schema/public
    unknown fields rejected
  }

  class Instance {
    <<block>>
    id UUIDv7, fixed at init
    slug, display_name
  }
  class CatalogueDB {
    catalogue.sqlite
    source of truth, numbered migrations
  }
  class EventLog {
    events table
    append-only by trigger, actor + source
  }
  class ConfigFiles {
    config.toml, policy.toml
    profile.toml, profile.md
    secrets.toml mode 600
  }
  class DataDir {
    data/ photos, vision output
    publish previews, reports
  }

  Agent ..> CLI : json commands
  Person ..> GUI : review by eye
  Person ..> CLI
  Timer ..> CLI : run

  GUI *-- Presenter
  GUI *-- QtView
  GUI *-- Runner
  Presenter ..> ScreenView : drives
  QtView ..|> ScreenView
  Presenter ..> Runner : writes, lookups
  Presenter ..> Services : reads
  Runner ..> Services

  CLI ..> Services

  Core *-- App
  Core *-- Services
  Core *-- PluginRegistry
  Core *-- Schemas
  Services ..> App : every call takes App
  Services ..> PluginRegistry : ports
  Services ..> Schemas : validate input and output

  App --> Instance : opens one
  Instance *-- "1" CatalogueDB
  Instance *-- "1" ConfigFiles
  Instance *-- "1" DataDir
  CatalogueDB *-- EventLog
```

## Plugin ports

Everything outside the instance sits behind a port, registered under a Python
entry-point group `bookshop_bandit.<group>`. Built-ins use the same groups as
third-party packages. Prose: [providers.md](../providers.md),
[publishing.md](../publishing.md), [spec.md › Feeds and notifications](../spec.md#feeds-and-notifications).

```mermaid
classDiagram
  direction LR

  class BookProvider {
    <<interface>>
    group: providers
    name
    lookup_isbn(isbn13) Candidate or None
    search(title, author) list~Candidate~
  }
  class BatchSearch {
    <<interface>>
    optional
    search_batch(queries) list~Candidate~
  }
  class LLMProvider {
    <<interface>>
    group: llm
    name
    interactive bool
    do(app, task) output
  }
  class FeedSource {
    <<interface>>
    group: feeds
    name, capabilities, cursor
    fetch(cursor) Iterable~Envelope~
    ack(message_id, outcome)
  }
  class Notifier {
    <<interface>>
    group: notifiers
    send(report, reply_to) message_id
  }
  class Publisher {
    <<interface>>
    group: publishers
    render(snapshot, out_dir) list~Path~
  }
  class Target {
    <<interface>>
    group: targets
    push(files, src_dir) result
  }
  class Segmenter {
    <<interface>>
    group: segmenters
    segment(image) list~RegionGeom~
  }
  class TextReader {
    <<interface>>
    group: text_readers
    read(image) text, confidence
  }

  OpenLibrary ..|> BookProvider
  OpenLibrary ..|> BatchSearch
  GoogleBooks ..|> BookProvider
  FixtureProvider ..|> BookProvider

  InteractiveProvider ..|> LLMProvider
  class HeadlessAgent {
    <<planned>>
  }
  class ApiModel {
    <<planned>>
  }
  HeadlessAgent ..|> LLMProvider
  ApiModel ..|> LLMProvider

  JmapFeed ..|> FeedSource
  JmapNotifier ..|> Notifier
  FileNotifier ..|> Notifier
  GuiNotifier ..|> Notifier

  JsonPublisher ..|> Publisher
  class MorePublishers {
    <<planned>>
    sqlite, csv, html, markdown, feed
  }
  MorePublishers ..|> Publisher
  LocalTarget ..|> Target
  RsyncTarget ..|> Target
  class MoreTargets {
    <<planned>>
    webdav, s3, git
  }
  MoreTargets ..|> Target

  ClassicalSegmenter ..|> Segmenter
  class LearnedSegmenter {
    <<planned>>
  }
  LearnedSegmenter ..|> Segmenter
  TesseractReader ..|> TextReader
  RapidOCRReader ..|> TextReader
  NullReader ..|> TextReader
```

**Data carried across the ports:**

| Type | Port | Notes |
| --- | --- | --- |
| `Candidate` | `BookProvider` | What the source says, never guessed. `score` and `provenance` are filled by the core |
| `task` / output JSON | `LLMProvider` | Output is validated against `schema/llm/<kind>.json` before an applier uses it |
| `Envelope` | `FeedSource` | `message_id`, `sender_verified`, `route`, `text`, lazy `attachments`, `in_reply_to` |
| `Report` | `Notifier` | Numbered items, mapped back to IDs through `report_items` |
| `PublicSnapshot` | `Publisher` | Already allow-listed, so a publisher cannot leak a private field |
| `RegionGeom` | `Segmenter` | Outline and rotation of one region |
