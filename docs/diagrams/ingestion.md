# Ingestion (activity)

A SysML activity diagram of `ingest(item) → accepted | staged` and what happens to a
staged item afterwards, drawn as a Mermaid flowchart. Every input channel ends in this
one service. Prose: [spec.md › Ingestion and matching](../spec.md#ingestion-and-matching).
Code: `staging.py` (`look_up`, `assess`, `auto_accept_hold`, `group_of`).

## Assess and auto-accept

Provider lookups run before the write lock is taken. The catalogue checks and the
decision run under it, against the catalogue as it is at that moment. The decision
gates are the checks of `auto_accept_hold`, in order. The first gate that fails is the
reason the item is held.

```mermaid
flowchart TD
  start(("start")) --> channels["Input channels<br/>add --isbn · stage add --batch · feed fast path<br/>task appliers: read_regions, read_tile, parse_text"]
  channels --> isbn{"Valid ISBN-13?<br/>typed, scanned or barcode"}

  subgraph lookup["look_up: before the write lock"]
    isbn -->|yes| byisbn["lookup_isbn in providers.order<br/>stop at the first that knows it"]
    isbn -->|"no: title read"| bytitle["search_batch pool, else search<br/>stop once a score ≥ plausible (0.7)"]
    byisbn --> rank["Score · group candidates by work · keep top 5<br/>single match: above auto_threshold with margin<br/>else MULTIPLE_CANDIDATES or NO_MATCH"]
    bytitle --> rank
  end

  subgraph assess["assess: under app.write()"]
    rank --> flags["Resolve location · flag NO_LOCATION, UNREADABLE_REGION,<br/>PARTIAL_SPINE, LOW_CONFIDENCE (&lt; 0.6), NO_ISBN"]
    flags --> dup{"Work already held, or an open<br/>staged item for the same book?"}
    dup -->|"yes, and no --allow-duplicate"| pd["flag POSSIBLE_DUPLICATE"]
    dup -->|no| auth["Author check<br/>near match → AUTHOR_AMBIGUOUS"]
    pd --> auth
    auth --> store["Insert ingest_item<br/>pending if every provider failed, else needs_input<br/>log ingest.stage"]
  end

  store --> g0{"auto_accept on?"}
  g0 -->|yes| g1{"Lookup succeeded?"}
  g1 -->|yes| g2{"Exactly one match?"}
  g2 -->|yes| g3{"Location known?"}
  g3 -->|yes| g4{"No blocking flag?<br/>NO_ISBN allowed on a title read"}
  g4 -->|yes| g5{"Has an ISBN?"}
  g5 -->|yes| accept["Accept<br/>upsert work + edition · add copy · route tags<br/>log ingest.accept · exit 0"]
  g5 -->|"no: title only"| t1{"auto_accept_titles on, and<br/>read confidence ≥ 0.9?"}
  t1 -->|yes| t2{"Author read, and the top candidate's<br/>title + an author's surname equal it?"}
  t2 -->|yes| t3{"No other work matches<br/>the reading as exactly?"}
  t3 -->|yes| acceptw["Accept at work level<br/>no edition or ISBN · keeps NO_ISBN · exit 0"]

  g0 -->|no| staged
  g1 -->|no| staged
  g2 -->|no| staged
  g3 -->|no| staged
  g4 -->|no| staged
  t1 -->|no| staged
  t2 -->|no| staged
  t3 -->|no| staged
  staged["Staged with reason codes · exit 3"] --> review(("to review"))
  accept --> done((("accepted")))
  acceptw --> done
```

## Review groups and resolution

Each open item is in one review group, chosen by the decision it needs. The checks run
in the order shown (`group_of`). A person, or the skill relaying a person's answers,
then settles it. Nothing is ever accepted without a person except by the rule above.

```mermaid
flowchart TD
  review(("staged item")) --> p{"Lookup pending?"}
  p -->|yes| gpending["pending<br/>not a question"]
  p -->|no| u{"UNREADABLE_REGION?"}
  u -->|yes| gunread["unreadable"]
  u -->|no| c{"Any candidates?"}
  c -->|no| gnomatch["no_match"]
  c -->|yes| m{"MULTIPLE_CANDIDATES?"}
  m -->|yes| gchoose["choose"]
  m -->|no| e{"Only NO_ISBN, and title +<br/>surname equal the reading?"}
  e -->|yes| gexact["exact"]
  e -->|no| gcheck["check"]

  gpending --> retry["stage retry · run<br/>look up again"]
  retry -.->|"back through ingest rules"| review
  gexact --> confirm["stage confirm ID…<br/>one yes to a list of titles<br/>all or none"]
  confirm -->|"second copy of one just accepted"| left["left staged as POSSIBLE_DUPLICATE"]
  left -.-> review

  gchoose --> resolve
  gcheck --> resolve
  gnomatch --> resolve
  gunread --> resolve
  gexact --> resolve
  resolve["stage resolve ID<br/>CLI · GUI review keys · report reply by number"] --> understood{"Core understands<br/>the answer?<br/>2 · skip · yes · year ·<br/>hardback · ISBN"}
  understood -->|no| corr["parse_correction task · exit 3"]
  corr -.->|"applier turns it into operations"| resolve
  understood -->|"needs more"| ask["exit 3 with needs: ask again"]
  ask -.-> resolve
  understood -->|"skip, or no answer"| stays((("stays staged")))

  recheck["stage recheck<br/>current rules on stored candidates"] -.-> review

  confirm --> accepted((("accepted")))
  understood -->|"pick · ISBN · manual"| accepted
  gchoose & gcheck & gnomatch & gunread & gexact --> reject["stage reject<br/>after confirmation"]
  reject --> rejected((("rejected")))
```
