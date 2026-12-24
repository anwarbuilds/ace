"""Companies this user wants covered, whether or not a tracker lists them.

Discovery used to be entirely downstream of three community-maintained
README files (``HELD_OUT_LISTS`` in benchmark.py). That made ACE's recall
a function of whoever edits those files. A real example settled it: the
user found a Cursor posting by hand and asked why ACE had missed it.
Cursor runs on Ashby, an adapter ACE has supported from the start, and
``find_board("Cursor")`` resolves its board in one call with 128 jobs
behind it. None of the three lists mentions Cursor even once, so no
automated path could ever have reached it.

The machinery was never the problem. The list of names was.

So this is the list ACE owns. Add a company here and the next
``discover_boards`` run probes it, verifies the board really belongs to
that employer, and registers it. Nothing is registered on a guess: the
prober checks the board's own metadata or page text against the name
before accepting it, because two employers can share a name and a wrong
subscription fills the queue with somebody else's jobs under a name the
user recognises -- harder to notice than a gap.

A name that resolves to nothing is not a mistake. It stays here and is
retried, because a company that self-hosts today may move onto a
supported board tomorrow, and because the careers-page route finds
tokens the name-guessing route cannot.

Grouped only for readability; the grouping carries no behaviour.

**Write names that identify one company.** Verification compares a
board's declared name against the name here, and a short generic name
passes against the wrong employer: "Aurora" matched a board declaring
itself "Aurora Labs", which is a Web3 company and not the self-driving
one meant. It was registered, caught in an audit and removed. Prefer
"Aurora Innovation" over "Aurora", "Bolt Financial" over "Bolt". The
verification is a floor, not a substitute for saying what you mean.
"""

from __future__ import annotations


# AI labs, model providers and the tooling around them. The tier this
# user targets most heavily, and the one the community trackers are
# slowest to pick up because these companies are newest.
AI_AND_TOOLING = (
    "Cursor",
    "Perplexity",
    "Cohere",
    "Mistral",
    "Glean",
    "Harvey",
    "Sierra",
    "Abridge",
    "Runway",
    "ElevenLabs",
    "Suno",
    "Together AI",
    "Fireworks AI",
    "Groq",
    "Cerebras",
    "Lambda Labs",
    "Modal",
    "Replicate",
    "Baseten",
    "LangChain",
    "Pinecone",
    "Chroma",
    "Weights & Biases",
    "Scale AI",
    "Anthropic",
    "OpenAI",
    "Figure AI",
    "Physical Intelligence",
    "World Labs",
    "Luma AI",
    "Pika",
    "Synthesia",
    "AssemblyAI",
    "Deepgram",
    "Speechmatics",
    "Hume AI",
    "Character AI",
    "Inflection AI",
    "Adept",
    "Imbue",
    "Magic.dev",
    "Poolside",
    "Codeium",
    "Tabnine",
    "Sourcegraph",
    "Augment Code",
    "Cognition",
    "Reflection AI",
    "Decagon",
    "Clay Labs",
    "Writer",
    "Typeface",
    "Jasper",
    "Copy.ai",
    "Descript",
    "Captions",
    "HeyGen",
    "Tavus",
    "LlamaIndex",
    "Haize Labs",
    "Patronus AI",
    "Galileo",
    "Arize AI",
    "Humanloop",
    "Braintrust",
    "Freeplay",
    "Unstructured",
    "Vespa",
    "Qdrant",
    "Weaviate",
    "Zilliz",
    "Marqo",
    "Voyage AI",
    "Contextual AI",
    "Sana Labs",
    "Dust",
    "Lindy",
    "Mem Labs",
    "Rewind AI",
    "Granola",
)


# Developer tools, infrastructure and data platforms.
INFRASTRUCTURE = (
    # Both found the way this list is supposed to make unnecessary:
    # the user was sent a posting and asked why ACE had not been. Their
    # boards were readable Greenhouse the whole time -- they were never
    # on the list to look at.
    "Algolia",
    "Vercel",
    "Supabase",
    "Render",
    "Fly.io",
    "Temporal",
    "Confluent",
    "Databricks",
    "Snowflake",
    "dbt Labs",
    "Fivetran",
    "Airbyte",
    "Grafana Labs",
    "HashiCorp",
    "Cloudflare",
    "Datadog",
    "Sentry",
    "Postman",
    "Docker",
    "GitLab",
    "JFrog",
    "CircleCI",
    "Buildkite",
    "Netlify",
    "Railway",
    "Heroku",
    "DigitalOcean",
    "Linode",
    "Scaleway",
    "Equinix",
    "Cockroach Labs",
    "PlanetScale",
    "Neon",
    "Timescale",
    "SingleStore",
    "ClickHouse",
    "StarTree",
    "Imply",
    "Materialize",
    "Estuary",
    "Prefect",
    "Dagster Labs",
    "Astronomer",
    "Monte Carlo",
    "Great Expectations",
    "Hex",
    "Sigma Computing",
    "Omni Analytics",
    "Preset",
    "Metabase",
    "Starburst",
    "Dremio",
    "Redpanda",
    "StreamNative",
    "Upstash",
    "Redis",
    "MongoDB",
    "Elastic",
    "Couchbase",
    "InfluxData",
    "Chronosphere",
    "Honeycomb",
    "Lightstep",
    "New Relic",
    "Dynatrace",
    "Splunk",
    "Sumo Logic",
    "PagerDuty",
    "incident.io",
    "Vanta",
    "Drata",
    "Snyk",
    "Semgrep",
    "Chainguard",
    "Wiz",
    "Orca Security",
    "Lacework",
    "Aqua Security",
    "Sysdig",
    "Tailscale",
    "Teleport",
    "1Password",
    "Okta",
    "Auth0",
    "Clerk",
    "WorkOS",
    "Stytch",
    "Descope",
    "Kong",
    "Speakeasy",
    "Stainless",
)


# Product companies with large engineering organisations.
PRODUCT = (
    # Their own product is the job board, and it refuses automated
    # access -- robots.txt disallows the posting pages and the careers
    # site answers 403. Tracked anyway: a company ACE cannot reach
    # should be visible as a known gap rather than absent from the
    # list, which is indistinguishable from never having considered it.
    "Indeed",
    "Linear",
    "Retool",
    "Airtable",
    "Notion",
    "Figma",
    "Canva",
    "Miro",
    "Loom",
    "Webflow",
    "Reddit",
    "Discord",
    "Twitch",
    "Roblox",
    "Unity",
    "Epic Games",
    "Instacart",
    "DoorDash",
    "Uber",
    "Lyft",
    "Airbnb",
    "Booking.com",
    "Expedia",
    "Pinterest",
    "Snap",
    "Spotify",
    "Duolingo",
    "Grammarly",
    "Calendly",
    "Asana",
    "Monday.com",
    "ClickUp",
    "Atlassian",
    "Slack",
    "Zoom",
    "Dropbox",
    "Box",
    "Smartsheet",
    "Coda",
    "Superhuman",
    "Front",
    "Intercom",
    "Zendesk",
    "Freshworks",
    "HubSpot",
    "Klaviyo",
    "Braze",
    "Iterable",
    "Customer.io",
    "Amplitude",
    "Mixpanel",
    "Heap",
    "PostHog",
    "Segment",
    "Rudderstack",
    "Optimizely",
    "LaunchDarkly",
    "Statsig",
    "Split",
    "Contentful",
    "Sanity",
    "Storyblok",
    "Shopify",
    "BigCommerce",
    "Squarespace",
    "Wix",
    "Etsy",
    "Faire",
    "Whatnot",
    "StockX",
    "Poshmark",
    "Peloton",
    "Strava",
    "Headspace",
    "Calm",
    "Noom",
    "Hinge Health",
    "Ro",
    "Oscar Health",
    "Devoted Health",
    "Included Health",
    "Cedar",
    "Komodo Health",
    "Tempus",
    "Flatiron Health",
    "Benchling",
    "Recursion",
    "insitro",
    "Ginkgo Bioworks",
    "Color Health",
    "Grail",
    "23andMe",
)


# Fintech.
FINTECH = (
    "Ramp",
    "Brex",
    "Mercury",
    "Plaid",
    "Chime",
    "Affirm",
    "Marqeta",
    "Coinbase",
    "Robinhood",
    "Stripe",
    "Upstart",
    "Block",
    "Deel",
    "Rippling",
    "Gusto",
    "Justworks",
    "PayPal",
    "Adyen",
    "Checkout.com",
    "Wise",
    "Revolut",
    "Monzo",
    "N26",
    "SoFi",
    "Betterment",
    "Wealthfront",
    "Carta",
    "AngelList",
    "Addepar",
    "Bilt",
    "Nubank",
    "Toast",
    "Square",
    "Shift4",
    "Bolt Financial",
    "Modern Treasury",
    "Unit Finance",
    "Column Bank",
    "Increase",
    "Lithic",
    "Highnote",
    "Alloy",
    "Persona",
    "Sardine",
    "Sift",
    "Socure",
    "Middesk",
    "Pilot",
    "Bench",
    "Puzzle",
    "Navan",
    "Expensify",
    "Bill.com",
    "Melio",
    "Tipalti",
    "Airwallex",
    "Rho",
    "Arc Technologies",
    "Kraken",
    "Gemini Trust",
    "Circle Internet Financial",
    "Fireblocks",
    "Chainalysis",
    "Alchemy",
    "Anchorage Digital",
    "Uniswap Labs",
    "Jane Street",
    "Hudson River Trading",
    "Citadel Securities",
    "Two Sigma",
    "Jump Trading",
    "DRW",
    "IMC Trading",
    "Akuna Capital",
    "Old Mission Capital",
    "Belvedere Trading",
    "SIG",
    "Five Rings",
    "Radix Trading",
    "XTX Markets",
    "Point72",
    "Millennium",
    "Balyasny",
    "AQR Capital Management",
    "Bridgewater Associates",
    "D. E. Shaw",
)


# Robotics, autonomy, aerospace and defence. Several of these are
# export-controlled and will be rejected by the gate on citizenship
# grounds; they are listed anyway, because the gate deciding is the
# right outcome and silently not looking is not.
AUTONOMY_AND_HARDWARE = (
    "Anduril",
    "Applied Intuition",
    "Waymo",
    "Zoox",
    "Nuro",
    "Rivian",
    "Lucid Motors",
    "Joby Aviation",
    "Astranis",
    "SpaceX",
    "Blue Origin",
    "Relativity Space",
    "Rocket Lab",
    "Firefly Aerospace",
    "Stoke Space",
    "Varda Space Industries",
    "K2 Space",
    "Planet Labs",
    "Capella Space",
    "Muon Space",
    "Shield AI",
    "Skydio",
    "Saronic",
    "Castelion",
    "Epirus",
    "Hadrian",
    "Chef Robotics",
    "Ambi Robotics",
    "Dexterity",
    "Agility Robotics",
    "Boston Dynamics",
    "Cruise",
    "Aurora Innovation",
    "Kodiak Robotics",
    "Gatik",
    "May Mobility",
    "Wayve",
    "Motional",
    "Tesla",
    "Polestar",
    "Archer Aviation",
    "Beta Technologies",
    "Zipline",
    "Wing",
    "Anduril Industries",
    "Palantir",
    "Vannevar Labs",
    "Primer",
    "Rebellion Defense",
    "Applied Materials",
    "NVIDIA",
    "AMD",
    "Intel",
    "Qualcomm",
    "Broadcom",
    "Marvell",
    "Arm",
    "Synopsys",
    "Cadence",
    "Astera Labs",
    "SambaNova Systems",
    "Tenstorrent",
    "Etched",
    "d-Matrix",
    "Rain AI",
)


TARGET_COMPANIES: tuple[str, ...] = (
    AI_AND_TOOLING
    + INFRASTRUCTURE
    + PRODUCT
    + FINTECH
    + AUTONOMY_AND_HARDWARE
)


# Curated names are probed before the trackers' names, and polled more
# often once registered, because they are the user's own picks rather
# than a list someone else happened to publish.
CURATED_POLL_INTERVAL_SECONDS = 900


# Where each provider's boards are polled from, for the providers whose
# account alone does not say. Workday and Eightfold carry their own
# host from discovery, because theirs is per tenant.
#
# Greenhouse and Ashby default it themselves, but Lever refuses without
# one, and every board the prober registered failed with "Lever
# source_host is required" before this was set. Found by auditing which
# sources had never polled.
SOURCE_HOSTS = {
    "lever": "jobs.lever.co",
    "ashby": "jobs.ashbyhq.com",
    "greenhouse": (
        "job-boards.greenhouse.io"
    ),
    "smartrecruiters": (
        "jobs.smartrecruiters.com"
    ),
    "ibm": "www-api.ibm.com",
    "atlassian": "www.atlassian.com",
    "apple": "jobs.apple.com",
    "shopify": "www.shopify.com",
    "gem": "api.gem.com",
    "google": "www.google.com",
}


# Eightfold answers ten postings a page whatever is asked for, so a
# large board costs two or three hundred requests a poll, all to one
# shared edge -- and it refused ACE on every tenant after its boards
# were swept together. Its boards are registered hourly; one that turns
# out to matter can be polled more often by hand.
REGISTRATION_POLL_INTERVAL_SECONDS = {
    "eightfold": 3600,
    "eightfold_pcsx": 3600,
    # Workday pages twenty postings at a time, and a feed's links named
    # 556 Workday boards ACE had never read: at fifteen minutes each
    # they would put tens of thousands of requests an hour on Workday's
    # shared edge, which also serves NVIDIA, Salesforce and Chewy. A new
    # Workday or Oracle board starts hourly and is promoted to fifteen
    # minutes the first time it produces a passing role.
    "workday": 3600,
    "oracle_recruiting": 3600,
    # An employer's own careers site (DIS-19) lists every posting in a
    # sitemap that can run to thousands of entries: hourly until it
    # produces a passing role, like the second doors added by hand.
    "jobposting_sitemap": 3600,
}


# Providers whose public API returns a whole board in one request, so
# polling one every fifteen minutes costs four requests an hour. Their
# boards are never left on a daily cadence, whatever they have produced:
# Cloudflare, Affirm, Airtable and Duolingo were among 72 boards still
# polled daily on 2026-10-05, and Duolingo's roles reached the feed a
# day before ACE saw them on Duolingo's own board.
SINGLE_REQUEST_PROVIDERS = frozenset(
    {
        "greenhouse",
        "ashby",
        "lever",
        "smartrecruiters",
    }
)


# Boards registered from startup talent networks (2026-10-29), several
# hundred at once. One already showing a role that passes is polled at
# its provider's cadence; the rest hourly, and promoted the first time
# they produce a passing role. Fifteen minutes for all of them would add
# about a third to the scheduler's work for boards that, so far, post
# only roles the owner would not apply to.
NETWORK_DISCOVERY_SOURCE = "talent_network"

# Boards the lead ledger's own check found and added (2026-11-12): read,
# one employer's, hiring US engineers. Polled like network boards.
LEAD_DISCOVERY_SOURCE = "lead_ledger"

NETWORK_POLL_INTERVAL_SECONDS = 3600


# How often a board that has produced a passing role is polled. Fifteen
# minutes everywhere but Eightfold, whose shared edge refused ACE on
# every tenant after its boards were swept together.
PRODUCTIVE_POLL_INTERVAL_SECONDS = {
    "eightfold": 3600,
    "eightfold_pcsx": 3600,
}


def productive_interval(
    source_type: str,
) -> int:
    """How often a board that has produced a passing role is polled."""

    return PRODUCTIVE_POLL_INTERVAL_SECONDS.get(
        source_type,
        CURATED_POLL_INTERVAL_SECONDS,
    )


def registration_interval(
    source_type: str,
) -> int:
    """How often a newly registered board of this type is polled."""

    return REGISTRATION_POLL_INTERVAL_SECONDS.get(
        source_type,
        CURATED_POLL_INTERVAL_SECONDS,
    )


# Lanes that carry many employers under one source, rather than one
# employer's own board.
#
# Holding a job from one of these says nothing about whether ACE can
# read that employer. It is the aggregator that ACE can read, and what
# arrives is whatever slice the aggregator chose to list.
#
# This distinction is load-bearing for coverage. Treating a feed job as
# proof of reach is what let Two Sigma sit unprobed: five of its roles
# arrived through the curated feed, the company counted as reached, and
# its own board -- 55 live roles, including the campus software
# engineering posts in Houston and New York -- was never looked for.
MULTI_EMPLOYER_SOURCES: frozenset[str] = frozenset(
    {
        "simplify",
        "ripplematch",
        "zapply",
        "workable_feed",
        # FreeHire's Workday postings (owner, 2026-12-07): copies, never reach.
        "freehire",
        # NLx's newest software postings (owner, 2026-12-12): copies, never reach.
        "nlx",
    }
)


# Boards that pass every check ACE can make and belong to somebody
# else anyway.
#
# Two real companies can share a name, and when they do, no automated
# check separates them. The board declares "Glean"; the list says
# "Glean"; the names match because they *are* the same name. Only
# reading what the company does tells them apart, and that is a
# judgement, not a rule -- which is why discovery proposes and a human
# confirms, and why the confirmation has somewhere to be written down.
#
# Each entry here is a board that was proposed, looked at, and found
# to be a different employer. Without this they would be proposed
# again on the next sweep, and the reason they were rejected would
# live only in whoever remembered rejecting them.
NAMESAKE_BOARDS: frozenset[tuple[str, str]] = frozenset(
    {
        # Glean AI, an expense-management fintech founded by Howard
        # Katzenberg. The Glean on this list is the enterprise search
        # company at glean.com.
        (
            "smartrecruiters",
            "glean",
        ),
        # The Astera Institute, a private research foundation in
        # Emeryville. The Astera Labs on this list designs
        # semiconductor connectivity.
        (
            "ashby",
            "astera",
        ),
    }
)


def is_namesake(
    source_type: str,
    source_account: str,
) -> bool:
    """Whether this board was checked by hand and found to be
    another company of the same name."""

    return (
        source_type,
        source_account,
    ) in NAMESAKE_BOARDS
