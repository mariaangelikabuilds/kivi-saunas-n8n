#!/usr/bin/env python3
"""Load the Kivi Saunas sample data into Zoho CRM and Zoho Books.

  python3 scripts/zoho_bootstrap.py                       # the local mock (used by setup.sh)
  python3 scripts/zoho_bootstrap.py --env-file .env.zoho  # your real Zoho account
  python3 scripts/zoho_bootstrap.py --env-file .env.zoho --dry-run

What it makes, skipping anything that already exists (safe to run again):
  Zoho CRM   Products     every product in the Kivi catalogue (Postgres), by Product_Code,
                          plus the "CRM only" products in zoho/sample_data.json
             Contacts     the sample customers, by email
             Sales_Orders the sample sales orders, by Subject
  Zoho Books Items        every catalogue product, by SKU, with the 10% GST tax if one exists

Against a real account it lists what it will create and asks before writing anything.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from zoho_api import Zoho, ZohoError, is_mock, load_settings  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def catalogue():
    """Active products from the Kivi database, via psql in the postgres container."""
    query = ("SELECT coalesce(json_agg(json_build_object('sku', sku, 'name', name, 'price', unit_price, "
             "'category', category) ORDER BY sku), '[]') FROM products WHERE active")
    out = subprocess.run(["docker", "compose", "exec", "-T", "postgres", "psql", "-U", "kivi", "-d", "kivi_ops",
                          "-At", "-c", query], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def chunks(items, n=100):
    for i in range(0, len(items), n):
        yield items[i:i + n]


def plan_and_apply(z, sample, products, dry_run, confirm):
    plan = []           # (description, function) pairs, run in order after confirmation
    report = {}

    # ---- CRM products --------------------------------------------------------------
    wanted = [{"Product_Code": p["sku"], "Product_Name": p["name"], "Unit_Price": float(p["price"]),
               "Product_Active": True} for p in products]
    wanted += [{**p, "Product_Active": True} for p in sample["crm_only_products"]]
    product_ids, new_products = {}, []
    for p in wanted:
        found = z.crm_search("Products", criteria=f"(Product_Code:equals:{p['Product_Code']})")
        if found:
            product_ids[p["Product_Code"]] = found[0]["id"]
        else:
            new_products.append(p)
    report["CRM products"] = (len(new_products), len(wanted) - len(new_products))

    def make_products():
        for batch in chunks(new_products):
            for p, pid in zip(batch, z.crm_insert("Products", batch)):
                product_ids[p["Product_Code"]] = pid
    if new_products:
        plan.append((f"create {len(new_products)} CRM product(s)", make_products))

    # ---- CRM contacts --------------------------------------------------------------
    contact_ids, new_contacts = {}, []
    for c in sample["contacts"]:
        found = z.crm_search("Contacts", email=c["Email"])
        if found:
            contact_ids[c["Email"]] = found[0]["id"]
        else:
            new_contacts.append(c)
    report["CRM contacts"] = (len(new_contacts), len(sample["contacts"]) - len(new_contacts))

    def make_contacts():
        for c, cid in zip(new_contacts, z.crm_insert("Contacts", new_contacts)):
            contact_ids[c["Email"]] = cid
    if new_contacts:
        plan.append((f"create {len(new_contacts)} CRM contact(s)", make_contacts))

    # ---- CRM sales orders ----------------------------------------------------------
    has_channel = "Sales_Channel" in z.crm_field_names("Sales_Orders")
    new_orders = [s for s in sample["sales_orders"]
                  if not z.crm_search("Sales_Orders", criteria=f"(Subject:equals:{s['Subject']})")]
    report["CRM sales orders"] = (len(new_orders), len(sample["sales_orders"]) - len(new_orders))

    def make_orders():
        records = []
        for s in new_orders:
            rec = {"Subject": s["Subject"], "Status": s["Status"],
                   "Contact_Name": {"id": contact_ids[s["contact_email"]]},
                   "Ordered_Items": [{"Product_Name": {"id": product_ids[code]}, "Quantity": qty, "List_Price": price}
                                     for code, qty, price in s["lines"]]}
            if has_channel:
                rec["Sales_Channel"] = s["Sales_Channel"]
            records.append(rec)
        z.crm_insert("Sales_Orders", records)
    if new_orders:
        plan.append((f"create {len(new_orders)} CRM sales order(s)"
                     + ("" if has_channel else " (no Sales_Channel field in your CRM, so channel is left out)"),
                     make_orders))

    # ---- Books items ---------------------------------------------------------------
    gst = next((t for t in z.books("GET", "/settings/taxes").get("taxes", [])
                if float(t.get("tax_percentage", 0)) == 10), None)
    existing = {i.get("sku") for i in z.books_all("/items", "items")}
    new_items = [p for p in products if p["sku"] not in existing]
    report["Books items"] = (len(new_items), len(products) - len(new_items))

    def make_items():
        for p in new_items:
            body = {"name": p["name"], "sku": p["sku"], "rate": float(p["price"]),
                    "description": f"Kivi Saunas {p['category']}", "product_type": "goods"}
            if gst:
                body["tax_id"] = gst["tax_id"]
            z.books("POST", "/items", body=body)
    if new_items:
        plan.append((f"create {len(new_items)} Books item(s)"
                     + (f" with tax {gst.get('tax_name')} 10%" if gst else " WITHOUT tax (no 10% tax found in Books)"),
                     make_items))

    print("\nWhat's there and what's missing:")
    for name, (missing, present) in report.items():
        print(f"  {name:18} {present} already there, {missing} to create")
    if not gst:
        print("  ! No 10% tax in Zoho Books. Invoice totals won't include GST, and workflow 03 will report"
              " a total mismatch for each order. Add GST under Settings > Taxes, then run this again.")
    if not plan:
        print("\nNothing to create.")
        return 0
    print("\nPlan:")
    for desc, _ in plan:
        print(f"  - {desc}")
    if dry_run:
        print("\nDry run: nothing was created.")
        return 0
    if confirm and input("\nCreate these in your Zoho account? [y/N] ").strip().lower() != "y":
        print("Stopped. Nothing was created.")
        return 1
    for desc, fn in plan:
        fn()
        print(f"  done: {desc}")
    print(f"\nFinished ({z.calls} API calls).")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env-file", help="file with ZOHO_* settings, e.g. .env.zoho (default: the local mock)")
    ap.add_argument("--dry-run", action="store_true", help="only show what would be created")
    ap.add_argument("--yes", action="store_true", help="don't ask before creating (the mock never asks)")
    args = ap.parse_args()

    settings = load_settings(args.env_file)
    mock = is_mock(settings)
    print(f"Zoho: {'local MOCK' if mock else settings['ZOHO_API_URL']}  (Books org {settings['ZOHO_BOOKS_ORG_ID']})")
    with open(os.path.join(ROOT, "zoho", "sample_data.json")) as f:
        sample = json.load(f)
    z = Zoho(settings)
    try:
        z.refresh()
        return plan_and_apply(z, sample, catalogue(), args.dry_run, confirm=not (mock or args.yes))
    except ZohoError as e:
        print(f"\nZoho said no: {e}")
        if e.status in (401, 403) or "invalid" in str(e).lower():
            print("Check the client id/secret, refresh token, scopes and data centre in your env file"
                  " (docs/zoho-setup.md).")
        return 2


if __name__ == "__main__":
    sys.exit(main())
