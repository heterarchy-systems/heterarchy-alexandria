"""Build contract dataclasses without spelling out every absent field."""

from __future__ import annotations

from dataclasses import MISSING, fields


def build[ContractT](contract: type[ContractT], **values: object) -> ContractT:
    """Construct a contract, passing an explicit None for each omitted nullable field."""
    absent = {
        field.name: None
        for field in fields(contract)  # type: ignore[arg-type]
        if field.default is MISSING
        and field.default_factory is MISSING
        and str(field.type).endswith("| None")
    }
    return contract(**(absent | values))
