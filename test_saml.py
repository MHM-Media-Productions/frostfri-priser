import datetime, unittest
from zoneinfo import ZoneInfo
import saml
Z = ZoneInfo("Europe/Copenhagen")
def at(d, h, m=0): return datetime.datetime(2026, 12, d, h, m, tzinfo=Z)
def kwh(v, **more): return {"priceType": {"value": "pricePerKWh"}, "value": v, "taxIncluded": True, "taxRate": 25, **more}
def window(a, b, start=None, end=None):
    return {"overallPeriod": {"overallStartTime": start, "overallEndTime": end, "validPeriod": [{"recurringTimePeriodOfDay": [{"startTimeOfPeriod": a, "endTimeOfPeriod": b}]}]}}
class Tests(unittest.TestCase):
    def test_price(self):
        self.assertEqual(saml.price_at([kwh(4.29)], at(28, 14)), 4.29)
        self.assertEqual(saml.price_at([kwh(4, taxIncluded=False)], at(28, 14)), 5)
        self.assertEqual(saml.price_at([kwh(4, taxIncluded=False, taxRate=0.25)], at(28, 14)), 5)
        self.assertIsNone(saml.price_at([{"priceType": {"value": "flatRate"}, "value": 9}], at(28, 14)))
        daily = [kwh(3), kwh(5, **window("16:00", "20:00")), kwh(2, **window("23:00", "06:00"))]
        self.assertEqual([saml.price_at(daily, at(28, h)) for h in (14, 17, 20, 23, 2)], [3, 5, 3, 2, 2])
        quarters = [kwh(3), kwh(6, **window("14:00", "14:15", "2026-12-28T00:00:00Z", "2026-12-29")), kwh(7, **window("14:00", "14:15", "2026-12-29T00:00:00Z", "2026-12-30"))]
        self.assertEqual([saml.price_at(quarters, at(d, 14, m)) for d, m in ((28, 5), (29, 5), (28, 20))], [6, 7, 3])
    def test_merge(self):
        places = saml.merge([("Norlys", 56, 10, [(False, 4.29), (False, None), (True, 4.69)], "A"), ("Norlys", 56, 10, [(True, 4.99)], "B"), ("X", 10, 10, [(False, 1)], "")])
        self.assertEqual(places, {("Norlys", 56, 10): (4.29, None)})
    def test_neighbours(self):
        a, b, c = ("Norlys", 56.0, 10.0), ("Aura", 56.0015, 10.0), ("Norlys", 57.0, 10.0)
        self.assertEqual(saml.neighbours([a, b, c], []), {a, b})
        self.assertEqual(saml.neighbours([c], [("", 57.0003, 10.0), ("Norlys A/S", 57.0009, 10.0)]), set())
        self.assertEqual(saml.neighbours([c], [("", 57.0009, 10.0)]), {c})
    def test_days(self):
        p = ("Norlys", 56.0, 10.0); q = ("Aura", 55.0, 10.0)
        first = saml.day_file({p: (4.59, None), q: (3, None)}, set(), at(27, 20), None, None)
        self.assertEqual(first["s"][1], [56.0, 10.0, 1, 0, [[1200, 4.59]], [], ""])
        late = saml.day_file({p: (4.59, None), q: (3, None)}, set(), at(27, 23, 10), first, None)
        self.assertEqual((late["s"][1][4], late["from"]), ([[1200, 4.59]], first["from"]))
        new = saml.day_file({p: (4.29, 4.69)}, {p}, at(28, 0, 10), None, late)
        self.assertEqual(new["s"], [[56.0, 10.0, 0, 1, [[0, 4.59], [10, 4.29]], [[10, 4.69]], ""]])
        self.assertEqual(saml.day_file({q: (3, None)}, set(), at(28, 1), new, late)["s"][1][4], [[0, 4.59], [10, 4.29]])
        self.assertEqual(saml.day_file({p: (4.29, None)}, set(), at(28, 9), None, late)["s"][0][4], [[540, 4.29]])
    def test_names(self):
        def v(x): return {"values": [{"value": x}]}
        road = {"locPointLocation": {"locLocationExtensionG": {"FacilityLocation": {"address": {"addressLine": [{"text": v("Havnen 1")}]}}}}}
        self.assertEqual([saml.title(s) for s in ({"name": v(" Hotel  Limfjorden ")}, {"locationReference": road}, {})], ["Hotel Limfjorden", "Havnen 1", ""])
        p = ("Norlys", 56.0, 10.0)
        self.assertEqual(saml.titles([(*p, [], "Hotel Limfjorden"), (*p, [], "Hotel"), (*p, [], "")]), {p: "Hotel"})
        first = saml.day_file({p: (4.29, None)}, set(), at(28, 9), None, None, {p: "Hotel"})
        self.assertEqual(first["s"][0][6], "Hotel")
        self.assertEqual(saml.day_file({}, set(), at(28, 10), first, None)["s"][0][6], "Hotel")
        first["s"][0] = first["s"][0][:6]
        self.assertEqual(saml.day_file({p: (4.29, None)}, set(), at(28, 10), first, None, {p: "Ny"})["s"][0][6], "Ny")
unittest.main()
