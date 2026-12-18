"""Catch silent breakage: when a site changes its layout, parsers usually don't crash,
they return empty fields. These checks turn that into a failed run with an alert."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class LayoutMonitor:
    required_fields: tuple[str, ...]
    max_empty_ratio: float = 0.2
    min_records: int = 1
    total: int = 0
    empty: dict[str, int] = field(default_factory=dict)

    def observe(self, record: dict) -> None:
        self.total += 1
        for name in self.required_fields:
            if record.get(name) in (None, "", [], {}):
                self.empty[name] = self.empty.get(name, 0) + 1

    def problems(self) -> list[str]:
        issues = []
        if self.total < self.min_records:
            issues.append(f"only {self.total} records parsed (expected at least {self.min_records})")
        for name in self.required_fields:
            missing = self.empty.get(name, 0)
            if self.total and missing / self.total > self.max_empty_ratio:
                issues.append(
                    f"'{name}' empty on {missing}/{self.total} records: the page layout probably changed"
                )
        return issues
