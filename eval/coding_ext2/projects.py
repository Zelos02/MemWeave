"""Hand-authored decisions, queries, counterexamples and executable project logic.

Values are literal, unique evidence spans. No query expansion or model-derived labels.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Project:
    name: str
    domain: str
    keywords: str
    # package, function, parameters, expression before and after the code change
    code: tuple[str, str, str, str, str]
    # Six concrete components discussed during the intervening sessions.
    components: tuple[str, ...]
    # key, original sentence, target span, query
    invariant: tuple[str, str, str, str]
    # key, subject, values, current query, historical query
    revision: tuple[str, str, tuple[str, ...], str, str]
    # key, source, span, paraphrase
    paraphrase: tuple[str, str, str, str]
    # source, span, follow-up
    prose: tuple[str, str, str]
    positives: tuple[str, ...]
    extra: tuple[str, str, tuple[str, ...], str] | None = None


DEV = (
    Project("quartz", "terminal preferences", "terminal flags precedence aliases completion",
            ("switchboard", "choose", "flags, defaults", "{**flags, **defaults}", "{**defaults, **flags}"),
            ("TOML reader for nested aliases", "shell completion generator", "flag spelling suggester",
             "terminal color detector", "home preference parser", "dotted argument expander"),
            ("precedence", "Flag precedence must always honor the explicit command line above saved preferences.",
             "explicit command line", "Which input wins our flag precedence rule?"),
            ("lookup", "preference lookup", ("CwdScan", "HomeRc", "XdgSeek"),
             "What handles preference lookup today?", "At kickoff which preference lookup was in force?"),
            ("prompts", "Never ask an operator for input inside unattended jobs. Select SilentAbort on ambiguity.",
             "SilentAbort", "How should headless invocations react to uncertain choices?"),
            ("A rainbow banner broke piped output because escape sequences were counted as letters. "
             "The terminal report names the culprit chromatic padding.",
             "chromatic padding", "Why did redirected text gain spurious width?"),
            ("edit", "rename", "dirty")),
    Project("gannet", "worker scheduling", "leasing deque backoff heartbeat starvation",
            ("dispatch", "delay", "attempt", "2 ** attempt", "min(600, 2 ** attempt)"),
            ("worker heartbeat expiry timer", "deferred deque iterator", "priority bucket selector",
             "leasing fence calculator", "starvation alarm", "dead letter payload sampler"),
            ("claimorder", "Worker claim order preserves oldest ready ticket first even after a restart.",
             "oldest ready ticket", "Which worker claim order survives a restart?"),
            ("delays", "retry backoff", ("FlatWait", "DoublePause", "JitterCap"),
             "Identify the present retry backoff.", "Which retry backoff applied at kickoff?"),
            ("draining", "During shutdown refuse fresh work and let running jobs finish under SoftDrain.",
             "SoftDrain", "How do we stop executors without interrupting ongoing assignments?"),
            ("The outage came from machines disagreeing about wall time. We measured a forty second skew "
             "between the two scheduler hosts.", "forty second skew",
             "What explained the premature expiry of assignments on different computers?"),
            ("delete", "staged", "commit")),
    Project("bracken", "request authentication", "issuer middleware bearer nonce audience",
            ("gatekeeper", "permitted", "aud, trusted", "bool(aud)", "aud in trusted"),
            ("middleware chain dispatcher", "issuer allowlist reader", "nonce replay journal",
             "audience claim matcher", "bearer header splitter", "signing certificate selector"),
            ("signatures", "Signature validation must run before parsing any untrusted identity claims.",
             "before parsing", "When does signature validation run relative to parsing?"),
            ("certsource", "issuer discovery", ("FileRoster", "WellKnown", "PinnedIssuer"),
             "Choose the accepted issuer discovery method.", "Recall our issuer discovery at kickoff."),
            ("denial", "Conceal whether an account exists by returning UniformDenial for failed logins.",
             "UniformDenial", "How can rejected credentials avoid revealing registered users?"),
            ("The reverse proxy glued two authorization fields together with a comma separator. "
             "Our header reader interpreted them as one credential.", "comma separator",
             "Why did duplicate proof of identity arrive as a single string?"),
            ("edit", "dirty", "staged")),
)


TEST = (
    Project("estuary", "change data replication", "watermark binlog snapshot offsets replica",
            ("tributary", "advance", "offsets, saved", "max(offsets, default=saved)",
             "max([saved, *offsets])"),
            ("binary log segment scanner", "replica lag gauge", "snapshot row unpacker",
             "watermark encoder", "tombstone translator", "partition offset merger"),
            ("checkpointing", "Persist the replication watermark only after the sink acknowledges every row.",
             "sink acknowledges every row", "At what point may replication persist the watermark?"),
            ("collision", "replica collision policy", ("ClockWins", "OriginWins", "FieldReconcile"),
             "Which replica collision policy is binding now?", "What was the replica collision policy at inception?"),
            ("rewind", "Repeated delivery must be harmless. Deduplicate incoming mutations with OriginLedger.",
             "OriginLedger", "How are duplicate database changes prevented from taking effect twice?"),
            ("The destination kept trailing blanks on fixed width columns. A nightly comparison classified "
             "identical records as divergent due to right padding.", "right padding",
             "What made matching rows appear unequal during the scheduled audit?"),
            ("edit", "rename", "dirty"),
            ("boundary", "snapshot cutoff", ("AfterDump", "BeforeDump"),
             "Where is the snapshot cutoff set these days?")),
    Project("willow", "distributed object caching", "eviction invalidation ttl freshness replicasets",
            ("canopy", "fresh", "age, ttl", "age <= ttl", "0 <= age < ttl"),
            ("edge expiry wheel", "invalidation broadcast receiver", "local hit counter",
             "eviction candidate heap", "warm object copier", "cache stampede suppressor"),
            ("bypass", "Bypass shared caching for personalized responses regardless of freshness.",
             "personalized responses", "Which responses must bypass shared caching?"),
            ("expiry", "cache expiry strategy", ("HardTtl", "ServeStale", "RefreshAhead"),
             "Tell me the live cache expiry strategy.", "Name the cache expiry strategy at inception."),
            ("herd", "Collapse simultaneous misses to one upstream request through FlightLatch.",
             "FlightLatch", "How is a thundering herd avoided when many clients need absent data?"),
            ("The invalidation packet was larger than the network frame. Losing the final fragment left "
             "zombie entries in the edge layer.", "final fragment",
             "What kept obsolete copies alive after a broadcast over the wire?"),
            ("delete", "commit", "staged"),
            ("routing", "shard placement", ("ModuloRing", "JumpRoute"), "How is shard placement currently computed?")),
    Project("abacus", "tenant invoicing", "invoice proration ledger rounding metering",
            ("tariffs", "cents", "units, price", "int(units * price)", "round(units * price)"),
            ("tenant rate resolver", "usage metering collector", "credit note assembler",
             "proration fraction reducer", "tax category loader", "ledger posting adapter"),
            ("denomination", "Amounts in every tenant invoice must use integer minor units end to end.",
             "integer minor units", "In which units should we store tenant invoice amounts?"),
            ("fraction", "proration rounding", ("RoundUp", "HalfAway", "HalfEven"),
             "State the current proration rounding convention.", "At inception how did proration rounding work?"),
            ("reversal", "A finalized bill cannot be edited. Issue a compensating credit via ContraEntry.",
             "ContraEntry", "How should a mistake on a settled invoice be corrected?"),
            ("A retired workspace still emitted consumption reports after midnight. The extra charge "
             "came from a lingering meter on its former host.", "lingering meter",
             "Why was a closed customer billed for additional overnight usage?"),
            ("edit", "delete", "dirty"),
            ("rebate", "discount layering", ("AddRates", "ChainRates"), "Which discount layering applies on renewals?")),
    Project("marionette", "extension discovery", "plugin registry entrypoints sandbox capabilities",
            ("theatre", "loadable", "grants, needs", "bool(grants & needs)", "needs <= grants"),
            ("plugin entrypoint enumerator", "capability negotiation table", "sandbox quota monitor",
             "extension manifest decoder", "registry refresh callback", "module unload observer"),
            ("trustgate", "Every extension must pass manifest validation before importing executable code.",
             "before importing executable code", "When must an extension pass manifest validation?"),
            ("discovery", "plugin discovery mechanism", ("DirectoryWalk", "RegistryRead", "EntryPointMap"),
             "Which plugin discovery mechanism should ship?", "How was plugin discovery mechanism defined at inception?"),
            ("deadlock", "Break circular dependencies by refusing to activate the offending group with CycleFence.",
             "CycleFence", "What happens if two add-ons require each other to start?"),
            ("After unloading the extension, a bound callback remained on the event bus. Its strong reference "
             "kept the module resident.", "strong reference",
             "Why could the garbage collector never reclaim memory from a removed add-on?"),
            ("rename", "staged", "commit"),
            ("precedent", "duplicate registration", ("LastLoad", "AbortPair"),
             "What governs duplicate registration for installations?")),
    Project("daybreak", "browser asset bundling", "sourcemap chunks minification treeshaking stylesheets",
            ("sunrise", "pack", "chunks", "list(set(chunks))", "list(dict.fromkeys(chunks))"),
            ("stylesheet order sorter", "browser chunk splitter", "minification pass manager",
             "sourcemap line decoder", "tree shaking analyzer", "asset filename hasher"),
            ("repeatability", "Bundle filenames must derive from the emitted bytes alone for reproducible builds.",
             "emitted bytes alone", "What determines bundle filenames on reproducible builds?"),
            ("splitter", "chunk splitting", ("PerPage", "VendorPack", "GraphCut"),
             "Which chunk splitting option is approved for production?", "At inception what drove chunk splitting?"),
            ("symbols", "Production stack traces are resolved privately. Publish HiddenMaps to the incident archive.",
             "HiddenMaps", "Where should debugging metadata go for failures seen by real customers?"),
            ("The optimizer dropped a stylesheet import because its package declared zero side effects. "
             "The page then rendered without the navigation theme.", "zero side effects",
             "Why did menu colors disappear following removal of unused JavaScript?"),
            ("dirty", "staged", "edit")),
)
