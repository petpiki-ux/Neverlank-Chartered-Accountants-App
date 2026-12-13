"""Capital allowance rules: 4-year straight line from the date acquired (nil after 4 years) and the passenger vehicle cost limit.
Standalone: the database modules are stubbed, only the engine in firm_tax.py is exercised."""
import os, sys, types
from datetime import date
sys.path.insert(0, os.environ.get("REPO", "."))
for name in ("cashbook", "qpd_calc", "extensions", "models"):
    if name not in sys.modules:
        m = types.ModuleType(name)
        sys.modules[name] = m
sys.modules["extensions"].db = types.SimpleNamespace()
for n in ("FirmAssetClass", "FirmTaxAssetRule", "FirmTaxCategoryRule", "FirmTaxLine", "FirmDeferredItem", "FirmYearEnd", "QPDInstalmentRate"):
    if not hasattr(sys.modules["models"], n):
        setattr(sys.modules["models"], n, type(n, (), {}))
import firm_tax as ft

fails = 0
def check(name, ok):
    global fails
    print(("PASS " if ok else "FAIL ") + name)
    fails += 0 if ok else 1
def near(a, b, tol=0.005):
    return a is not None and abs(a - b) <= tol

REF = date(2025, 12, 31)
RULE = ft.rule_dict(types.SimpleNamespace(method="WT_SL", wt_rate_percent=25.0, sia_percent=25.0, sia_years=4, sia_first_percent=None,
                                          cost_cap=None, prorata_first_year=False, verified=False))
CLASSES = [{"id": 1, "name": "Computer equipment"}, {"id": 2, "name": "Motor vehicles"}, {"id": 3, "name": "Passenger motor vehicles"}]
def asset(cost, acq, cls=1, desc="Asset", **kw):
    return dict({"cost": cost, "date_acquired": acq, "asset_class_id": cls, "description": desc, "asset_code": "A"}, **kw)
def cap(assets, target=REF, rule=RULE):
    return ft.capital_allowances(assets, CLASSES, {1: rule, 2: rule, 3: rule}, target, ref_end=target)

# ---- the starter rule
d = ft.default_rule("Computer equipment")
check("starter rule: straight line 25% for an ordinary class", d["method"] == "WT_SL" and d["wt"] == 25.0)
check("starter rule: plant, vehicles and furniture are 25% too", all(ft.default_rule(n)["method"] == "WT_SL" and ft.default_rule(n)["wt"] == 25.0 for n in ("Plant and machinery", "Motor vehicles", "Furniture")))
check("land and buildings keep their own rules", ft.default_rule("Land")["method"] == "NONE" and ft.default_rule("Buildings")["wt"] == 2.5)

check("the starter note fits the 250-character note column", all(len(ft.default_rule(n)["note"]) <= 250 for n in ("Computers", "Plant", "Motor vehicles", "Land", "Buildings")))

# ---- four years straight line, nil afterwards, automatic from the date
for acq, want_tv in ((date(2025, 3, 1), 7500), (date(2024, 3, 1), 5000), (date(2023, 3, 1), 2500), (date(2022, 3, 1), 0), (date(2020, 6, 1), 0), (date(2018, 1, 5), 0)):
    r = cap([asset(10000, acq)])
    check(f"bought {acq}: tax value at 31 Dec 2025 is {want_tv:,}", near(r["total"]["closing"], want_tv))
r = cap([asset(10000, date(2019, 5, 1))])
check("more than 4 years old: no allowance this year either", r["rows"] and near(r["rows"][0]["allowance"], 0) and near(r["rows"][0]["closing"], 0))
r = ft.simulate_asset(asset(10000, date(2022, 3, 1)), RULE, REF, date(2027, 12, 31))
check("allowances 2,500 a year for four years then nothing", [round(x["allowance"]) for x in r] == [2500, 2500, 2500, 2500, 0, 0])

# a tax value typed in: honoured for a recent asset, but nil for one bought more than 4 years before
r = cap([asset(10000, date(2019, 5, 1), opening_tax_value=4000.0, opening_as_at=date(2024, 12, 31))])
check("a typed tax value b/f does not keep an old asset alive: nil", near(r["total"]["closing"], 0) and near(r["total"]["opening"], 0))
r = cap([asset(10000, date(2023, 3, 1), opening_tax_value=4000.0, opening_as_at=date(2024, 12, 31))])
check("a recent asset keeps the tax value typed in (4,000 b/f, 2,500 allowance, 1,500 c/f)", near(r["total"]["opening"], 4000) and near(r["total"]["allowance"], 2500) and near(r["total"]["closing"], 1500))
r = cap([asset(10000, date(2021, 6, 1), opening_tax_value=4000.0, opening_as_at=date(2024, 12, 31))])
check("bought in 2021, all four fiscal years used by the 2024 year end: the typed value is overridden to nil", near(r["total"]["opening"], 0) and near(r["total"]["closing"], 0))
r = cap([asset(10000, date(2022, 6, 1), opening_tax_value=4000.0, opening_as_at=date(2024, 12, 31))])
check("bought in 2022 (under four years at 2024): the typed value is still used", near(r["total"]["opening"], 4000))
check("a slower rule (10% a year) is not forced to nil by the 4-year rule", not ft.allowances_used_up_by(date(2015, 1, 1), dict(RULE, wt=10.0), REF, date(2015, 12, 31)) )
r = cap([asset(10000, None, opening_tax_value=4000.0, opening_as_at=date(2024, 12, 31))])
check("with no date acquired the typed tax value is still the starting point", r["rows"] == [] or near(r["total"]["opening"], 4000))

# ---- passenger motor vehicles
check("above 10,000: limited to 10,000", near(ft.tax_cost(asset(25000, REF, 3, "Toyota Corolla sedan"), RULE, "Passenger motor vehicles"), 10000))
check("below the limit: cost as it is", near(ft.tax_cost(asset(8000, REF, 3, "Suzuki Swift hatchback"), RULE, "Motor vehicles"), 8000))
r = cap([asset(25000, date(2025, 2, 1), 3, "Toyota Corolla sedan")])
row = r["rows"][0]
check("schedule: tax cost 10,000, allowance 2,500, tax value 7,500, flagged", near(row["tax_cost"], 10000) and near(row["allowance"], 2500) and near(row["closing"], 7500) and row["passenger"] and row["capped"])
check("auto-detect from the description in a general class", ft.is_passenger_vehicle(asset(30000, REF, 2, "Toyota Fortuner SUV"), "Motor vehicles"))
check("a pick-up or truck is not a passenger vehicle", not ft.is_passenger_vehicle(asset(30000, REF, 2, "Toyota Hilux pick-up"), "Motor vehicles") and not ft.is_passenger_vehicle(asset(60000, REF, 2, "Isuzu truck"), "Motor vehicles"))
check("a plain 'Motor vehicles' asset with no passenger words is not limited", not ft.is_passenger_vehicle(asset(30000, REF, 2, "ABC 1234"), "Motor vehicles"))
check("a tick overrides the reading: ticked is limited, unticked is not", ft.is_passenger_vehicle(asset(30000, REF, 2, "ABC 1234", passenger_vehicle=True), "Motor vehicles")
      and not ft.is_passenger_vehicle(asset(30000, REF, 3, "Toyota sedan", passenger_vehicle=False), "Passenger motor vehicles"))
r = cap([asset(30000, date(2025, 2, 1), 2, "Company car", passenger_vehicle=False)])
check("unticked: full 30,000 is the base (allowance 7,500)", near(r["rows"][0]["allowance"], 7500) and not r["rows"][0]["capped"])
# class cost cap still works, and the lower of the two wins
rule_cap = dict(RULE, cap=8000.0)
check("class cost cap 8,000 on a passenger car: the lower, 8,000", near(ft.tax_cost(asset(30000, REF, 3, "Corolla sedan"), rule_cap, "Passenger motor vehicles"), 8000))
# disposal: proceeds above the capped cost are not recouped beyond it
r = cap([asset(25000, date(2024, 2, 1), 3, "Corolla sedan", disposed_on=date(2025, 6, 1), disposal_proceeds=20000.0)])
row = r["rows"][0]
check("sold for 20,000: recoupment is limited to the capped cost less the tax value (10,000 - 7,500 = 2,500)", near(row["recoupment"], 2500) and near(row["scrapping"], 0))

# ---- starter rules refreshed
R = types.SimpleNamespace
old_plant = R(verified=False, note="Starter rule: special initial allowance", method="SIA", wt_rate_percent=0.0)
old_veh = R(verified=False, note="Starter rule; enter the passenger vehicle cost cap if one applies", method="WT_SL", wt_rate_percent=20.0)
verified = R(verified=True, note="Starter rule", method="WT_SL", wt_rate_percent=10.0)
edited = R(verified=False, note="agreed with the client", method="WT_SL", wt_rate_percent=10.0)
check("an unverified starter plant rule is moved to 4-year straight line", ft.refresh_starter_rule(old_plant, "Plant and machinery") and old_plant.method == "WT_SL" and old_plant.wt_rate_percent == 25.0)
check("an unverified starter vehicle rule (20%) is moved to 25%", ft.refresh_starter_rule(old_veh, "Motor vehicles") and old_veh.wt_rate_percent == 25.0)
check("a second refresh changes nothing", not ft.refresh_starter_rule(old_veh, "Motor vehicles"))
check("a verified rule is never touched", not ft.refresh_starter_rule(verified, "Furniture") and verified.wt_rate_percent == 10.0)
check("a rule the preparer rewrote is never touched", not ft.refresh_starter_rule(edited, "Furniture") and edited.wt_rate_percent == 10.0)
print("ALL PASSED" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
