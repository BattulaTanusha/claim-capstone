"""Generate the sample files used by the Day 3 data and API plumbing lesson."""

import argparse
import csv
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path


ARTICLES = {
    "vpn-setup": (
        "it-ops",
        ["vpn", "network"],
        ["Before you start", "Install the client", "Troubleshooting"],
    ),
    "password-reset": (
        "service-desk",
        ["identity", "sso"],
        ["Self-service reset", "Locked accounts"],
    ),
    "expense-claims": (
        "finance",
        ["expenses"],
        ["What you can claim", "Deadlines", "Receipts"],
    ),
}

PRIORITY_VARIANTS = [
    "high",
    "High",
    " HIGH ",
    "hi",
    "urgent",
    "medium",
    "Medium",
    "med",
    "low",
    "Low",
    " low",
]
CATEGORIES = ["network", "identity", "hardware", "billing", "software"]
TAGS = [
    "vpn",
    "wifi",
    "sso",
    "mfa",
    "laptop",
    "printer",
    "invoice",
    "refund",
    "outlook",
    "teams",
]
TITLES = [
    "VPN drops every hour",
    "Cannot reset password",
    "Laptop fan noise",
    "Invoice mismatch",
    "Teams crashes on start",
    "Printer offline",
    "MFA code not arriving",
    "Refund not received",
]
FIELDS = [
    "id",
    "title",
    "priority",
    "category",
    "created_at",
    "closed_at",
    "customer_id",
    "tags",
]


def _format_date(value: datetime, rng: random.Random) -> str:
    formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M",
    ]
    return value.strftime(rng.choice(formats))


def generate_sample_data(
    data_dir: Path,
    seed: int = 7,
    *,
    include_invalid_examples: bool = False,
) -> list[Path]:
    """Create the lesson's Markdown, CSV, JSON, JSONL, YAML, and text fixtures."""
    rng = random.Random(seed)
    kb_dir = data_dir / "kb"
    kb_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "clean").mkdir(parents=True, exist_ok=True)

    for slug, (owner, tags, sections) in ARTICLES.items():
        body = "\n\n".join(
            f"## {heading}\n"
            f"{heading} for {slug.replace('-', ' ')}: follow the steps in order "
            f"and contact {owner} if stuck."
            for heading in sections
        )
        content = (
            f"---\nowner: {owner}\ntags: {tags}\n"
            f"updated: 2026-11-{rng.randint(1, 20):02d}\n---\n"
            f"# {slug.replace('-', ' ').title()}\n\n{body}\n"
        )
        (kb_dir / f"{slug}.md").write_text(content, encoding="utf-8")

    now = datetime.now(timezone.utc)
    rows: list[dict[str, str]] = []
    for number in range(1, 1181):
        created = now - timedelta(
            days=rng.randint(2, 330),
            hours=rng.randint(0, 23),
        )
        closed = (
            created + timedelta(days=rng.randint(0, 9))
            if rng.random() < 0.6
            else None
        )
        rows.append(
            {
                "id": str(1000 + number),
                "title": rng.choice(TITLES),
                "priority": rng.choice(PRIORITY_VARIANTS),
                "category": rng.choice(CATEGORIES),
                "created_at": _format_date(created, rng),
                "closed_at": (
                    closed.strftime("%Y-%m-%d %H:%M:%S") if closed else ""
                ),
                "customer_id": f"C-{rng.randint(1, 60):03d}",
                "tags": "; ".join(rng.sample(TAGS, rng.randint(1, 3))),
            }
        )

    if include_invalid_examples:
        for row in rng.sample(rows, 12):
            row["title"] = ""
        for row in rng.sample(rows, 6):
            row["title"] = "ok"
        for row in rng.sample(rows, 5):
            row["id"] += "a"
        for row in rng.sample(rows, 8):
            row["created_at"] = rng.choice(["not a date", "31/02/2026", ""])
        for row in rng.sample(rows, 4):
            row["closed_at"] = "2020-01-01 00:00:00"
        for row in rng.sample(rows, 7):
            row["customer_id"] = "C-999"
        rows.extend(dict(row, priority="high") for row in rng.sample(rows, 24))
    rng.shuffle(rows)

    with (data_dir / "tickets.csv").open(
        "w", newline="", encoding="utf-8-sig"
    ) as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    with (data_dir / "customers.csv").open(
        "w", newline="", encoding="utf-8"
    ) as file:
        writer = csv.writer(file)
        writer.writerow(["customer_id", "customer_name", "plan"])
        for customer_number in range(1, 61):
            writer.writerow(
                [
                    f"C-{customer_number:03d}",
                    f"Customer {customer_number}",
                    rng.choice(["basic", "pro", "enterprise"]),
                ]
            )

    articles = [
        {
            "slug": slug,
            "owner": owner,
            "views": rng.randint(50, 5000),
            "published": True,
            "reviewed_by": None,
        }
        for slug, (owner, _, _) in ARTICLES.items()
    ]
    (data_dir / "articles.json").write_text(
        json.dumps(articles, indent=2),
        encoding="utf-8",
    )

    events = [
        json.dumps({"event": "login", "user": f"u{number}"})
        for number in range(5)
    ]
    logout = (
        '{"event": "logout", "user": '
        if include_invalid_examples
        else json.dumps({"event": "logout", "user": "u2"})
    )
    events.insert(3, logout)
    (data_dir / "events.jsonl").write_text(
        "\n".join(events) + "\n",
        encoding="utf-8",
    )

    (data_dir / "legacy_titles.txt").write_bytes(
        "Café wifi down\n".encode("latin-1") + b"Printer jam\n"
    )
    (data_dir / "sources.yaml").write_text(
        "markdown:\n  path: data/kb\n"
        "csv:\n  path: data/tickets.csv\n  encoding: utf-8-sig\n"
        "api:\n  page_size: 20\n"
        + (
            "region: NO   # intentionally unquoted for the YAML parsing demo\n"
            if include_invalid_examples
            else 'region: "NO"\n'
        ),
        encoding="utf-8",
    )

    with (data_dir / "tickets_export.csv").open(
        "w", encoding="utf-8", newline=""
    ) as file:
        for number in range(200_000):
            file.write(f"{number},Ticket {number},medium,network\n")

    return sorted(path for path in data_dir.rglob("*") if path.is_file())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Generate the sample data files used by the Day 3 lesson."
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "data",
        help="destination directory (default: data next to this script)",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=7,
        help="random seed for reproducible sample values (default: 7)",
    )
    parser.add_argument(
        "--include-invalid-examples",
        action="store_true",
        help="add malformed rows for ingestion rejection exercises",
    )
    args = parser.parse_args()

    data_dir = args.output_dir.resolve()
    files = generate_sample_data(
        data_dir,
        seed=args.seed,
        include_invalid_examples=args.include_invalid_examples,
    )
    print(f"Generated {len(files)} files in {data_dir}:")
    for path in files:
        print(f"  {path.relative_to(data_dir)}")


if __name__ == "__main__":
    main()
