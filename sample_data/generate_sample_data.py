"""Generate a realistic business sales analytics dataset for demo & testing.

Includes:
- 24 months of realistic orders with upward trend and seasonality
- Strong correlations (units <-> revenue <-> cost <-> profit)
- Intentional data quality issues so users can demo Profiling & Cleaning:
  - Missing values (~3%)
  - Exact duplicate rows (8 rows)
  - Leading/trailing whitespace in region labels
  - Extreme outlier enterprise orders (4 orders)
"""

from __future__ import annotations

import random
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

SEED = 42
rng = random.Random(SEED)

REGIONS = ["North America", "Europe", "Asia Pacific", "Latin America"]
CATEGORIES = ["Software", "Cloud Services", "Hardware", "Consulting"]
CHANNELS = ["Direct Sales", "Partner", "Self-Serve"]

CATEGORY_PRICE = {
    "Software": (180, 420),
    "Cloud Services": (250, 600),
    "Hardware": (400, 1100),
    "Consulting": (800, 2200),
}
CATEGORY_MARGIN = {
    "Software": 0.72,
    "Cloud Services": 0.65,
    "Hardware": 0.34,
    "Consulting": 0.52,
}


def generate() -> pd.DataFrame:
    start = date(2024, 1, 1)
    rows: list[dict] = []

    for idx in range(1, 361):
        month_offset = (idx - 1) % 24
        day_offset = month_offset * 30 + rng.randint(0, 27)
        order_date = start + timedelta(days=day_offset)

        region = rng.choice(REGIONS)
        category = rng.choice(CATEGORIES)
        channel = rng.choice(CHANNELS)

        # Gentle upward growth trend + Q4 seasonal boost
        growth_factor = 1.0 + 0.03 * month_offset
        seasonal = 1.18 if order_date.month in (10, 11, 12) else 1.0

        units = max(1, int(round(rng.randint(3, 28) * growth_factor * seasonal)))
        low_p, high_p = CATEGORY_PRICE[category]
        unit_price = round(rng.uniform(low_p, high_p), 2)
        discount_pct = round(rng.choice([0.0, 0.0, 0.05, 0.1, 0.15]), 2)
        revenue = round(units * unit_price * (1.0 - discount_pct), 2)
        cost = round(revenue * (1.0 - CATEGORY_MARGIN[category] + rng.uniform(-0.04, 0.04)), 2)
        profit = round(revenue - cost, 2)
        satisfaction = round(min(5.0, max(1.5, rng.gauss(4.2, 0.55))), 1)

        rows.append(
            {
                "order_id": f"ORD-{1000 + idx}",
                "order_date": order_date.isoformat(),
                "region": region,
                "category": category,
                "channel": channel,
                "units": units,
                "unit_price": unit_price,
                "discount_pct": discount_pct,
                "revenue": revenue,
                "cost": cost,
                "profit": profit,
                "customer_satisfaction": satisfaction,
            }
        )

    # Intentional data quality artifacts for profiling/cleaning showcase
    for i in (12, 47, 98, 155, 220, 276):
        rows[i]["customer_satisfaction"] = None
    for i in (25, 110, 205):
        rows[i]["region"] = f"  {rows[i]['region']} "
    for i in (60, 180):
        rows[i]["channel"] = None
    for i in (33, 140, 250):
        rows[i]["revenue"] = None
    # Extreme enterprise outlier orders
    for i in (80, 195, 310):
        rows[i]["units"] = rows[i]["units"] * 6
        rows[i]["revenue"] = round(rows[i]["revenue"] * 6.5, 2) if rows[i]["revenue"] else 88500.0
        rows[i]["profit"] = round(rows[i]["revenue"] * 0.58, 2)
    # Exact duplicates
    for i in range(6):
        rows.append(dict(rows[i * 15]))

    return pd.DataFrame(rows)


def main() -> None:
    out_dir = Path(__file__).parent
    df = generate()
    csv_path = out_dir / "sales_analytics_demo.csv"
    xlsx_path = out_dir / "sales_analytics_demo.xlsx"
    df.to_csv(csv_path, index=False)
    df.to_excel(xlsx_path, index=False, engine="openpyxl")
    print(f"Generated {len(df)} rows -> {csv_path.name} and {xlsx_path.name}")


if __name__ == "__main__":
    main()
