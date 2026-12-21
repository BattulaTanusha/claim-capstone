import csv
import json
from pathlib import Path
from runpy import run_path

import yaml

from atlas.ingest.schemas import TicketInput

generate_sample_data = run_path(
    str(Path(__file__).parents[1] / "generate_sample_data.py")
)["generate_sample_data"]


def test_generated_sample_data_is_parseable_and_schema_valid(tmp_path: Path) -> None:
    generate_sample_data(tmp_path, seed=7)

    with (tmp_path / "customers.csv").open(
        newline="", encoding="utf-8"
    ) as customer_file:
        customer_ids = {
            row["customer_id"] for row in csv.DictReader(customer_file)
        }
    with (tmp_path / "tickets.csv").open(
        newline="", encoding="utf-8-sig"
    ) as ticket_file:
        ticket_rows = list(csv.DictReader(ticket_file))
        tickets = [TicketInput.model_validate(row) for row in ticket_rows]

    events = [
        json.loads(line)
        for line in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    sources = yaml.safe_load((tmp_path / "sources.yaml").read_text(encoding="utf-8"))

    assert len(tickets) == 1180
    assert len({ticket.id for ticket in tickets}) == len(tickets)
    assert all(ticket.created_at is not None for ticket in tickets)
    assert all(row["customer_id"] in customer_ids for row in ticket_rows)
    assert len(events) == 6
    assert all(isinstance(event, dict) for event in events)
    assert sources["region"] == "NO"