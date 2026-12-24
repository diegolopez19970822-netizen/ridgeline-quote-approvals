"""Read-only access to the nightly export. Files are only ever opened for reading."""
import csv
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from .clock import parse_timestamp


@dataclass(frozen=True)
class Product:
    part_number: str
    description: str
    unit: str
    list_price: Decimal


@dataclass(frozen=True)
class Customer:
    customer_id: str
    name: str
    region: str


@dataclass(frozen=True)
class ContractPrice:
    price: Decimal
    valid_from: date
    valid_to: date

    def is_valid_on(self, day: date) -> bool:
        return self.valid_from <= day <= self.valid_to


@dataclass(frozen=True)
class ReportingDb:
    exported_at: datetime
    products: dict[str, Product]
    customers: dict[str, Customer]
    contracts: dict[tuple[str, str], tuple[ContractPrice, ...]]

    @classmethod
    def load(cls, folder: Path) -> "ReportingDb":
        metadata = json.loads((folder / "export_metadata.json").read_text(encoding="utf-8"))
        contracts: dict[tuple[str, str], tuple[ContractPrice, ...]] = {}
        for row in _rows(folder / "contract_prices.csv"):
            key = (row["customer_id"], row["part_number"])
            contracts[key] = contracts.get(key, ()) + (
                ContractPrice(
                    price=Decimal(row["contract_price"]),
                    valid_from=date.fromisoformat(row["valid_from"]),
                    valid_to=date.fromisoformat(row["valid_to"]),
                ),
            )
        return cls(
            exported_at=parse_timestamp(metadata["exported_at"]),
            products={
                row["part_number"]: Product(
                    row["part_number"], row["description"], row["unit"], Decimal(row["list_price"])
                )
                for row in _rows(folder / "products.csv")
            },
            customers={
                row["customer_id"]: Customer(row["customer_id"], row["name"], row["region"])
                for row in _rows(folder / "customers.csv")
            },
            contracts=contracts,
        )


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))
