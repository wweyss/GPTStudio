"""Merge stray Yandex Direct campaigns into the main one and label ads by group (one-off, repeatable).

Default is a DRY RUN: prints what would change and writes nothing. Add --apply to write. Back up the database first.
  docker exec gptstudio_bot python scripts/merge_direct_campaigns.py --campaign 718161297 --export /tmp/export.csv
Reads DATABASE_URL from the environment. The Commander export (UTF-16 or UTF-8 text) maps ad id -> group name for the «Креатив» column.
"""
import argparse
import asyncio
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def read_export(path):
    raw = open(path, "rb").read()
    for encoding in ("utf-16", "utf-8-sig", "cp1251"):
        try:
            text = raw.decode(encoding)
        except UnicodeError:
            continue
        if "\t" in text:
            return text
    raise SystemExit("Не удалось прочитать выгрузку: ожидается текст с табуляциями (UTF-16 / UTF-8 / cp1251).")


async def run(campaign, labels, apply):
    from sqlalchemy.ext.asyncio import create_async_engine
    from database import database_url
    from marketing.store import MarketingStore
    engine = create_async_engine(database_url(), pool_pre_ping=True)
    try:
        async with engine.begin() as conn:
            plan = await MarketingStore().merge_direct_campaigns(conn, campaign, labels=labels, dry_run=not apply)
    finally:
        await engine.dispose()
    return plan


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--campaign", default=os.getenv("MARKETING_DIRECT_CAMPAIGN", ""), help="main campaign name (default: MARKETING_DIRECT_CAMPAIGN)")
    ap.add_argument("--export", help="Direct Commander export: ad id -> group name for the Creative column")
    ap.add_argument("--apply", action="store_true", help="write the changes (default: dry run)")
    args = ap.parse_args()
    if not args.campaign.strip():
        raise SystemExit("Укажите --campaign или MARKETING_DIRECT_CAMPAIGN.")
    from marketing.domain import commander_ad_groups
    labels = commander_ad_groups(read_export(args.export)) if args.export else {}
    plan = asyncio.run(run(args.campaign.strip(), labels, args.apply))
    print(("ПРИМЕНЕНО" if args.apply else "ПРОБНЫЙ ЗАПУСК, ничего не записано") + f" (подписей в выгрузке: {len(labels)})")
    for key, value in plan.items():
        print(f"  {key}: {value}")


if __name__ == "__main__":
    main()
