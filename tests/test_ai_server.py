"""The MCP server exposes the catalog tools with usable schemas. Needs mcp>=1.12,<2."""

import asyncio
import json
import unittest

try:
    from orbit_atlas import ai_server
except ImportError:  # mcp is missing, or is the incompatible 2.x series
    ai_server = None

from orbit_atlas.atlas import fields


def call(name, arguments):
    result = asyncio.run(ai_server.mcp.call_tool(name, arguments))
    if isinstance(result, tuple):  # list results come with structured output: {"result": [...]}
        return result[1]["result"]
    text, = [part.text for part in result]
    return json.loads(text)


@unittest.skipIf(ai_server is None, 'needs the MCP SDK: python -m pip install "mcp>=1.12,<2"')
class McpServerTests(unittest.TestCase):
    def test_tool_list_and_schemas(self):
        tools = {t.name: t for t in asyncio.run(ai_server.mcp.list_tools())}
        self.assertEqual(set(tools), {"describe_catalog", "get_object", "search_catalog",
                                      "sky_match", "predict_orbit", "itf_path_search"})
        for tool in tools.values():
            with self.subTest(tool=tool.name):
                self.assertTrue(tool.description and len(tool.description) > 40)
        self.assertEqual(set(tools["sky_match"].inputSchema["required"]),
                         {"ra_deg", "dec_deg", "utc", "observatory", "radius_arcsec"})
        self.assertEqual(set(tools["itf_path_search"].inputSchema["required"]), {"orbit", "start", "end"})
        self.assertEqual(tools["get_object"].inputSchema["required"], ["identifier"])

    def test_describe_catalog(self):
        info = call("describe_catalog", {})
        self.assertEqual(info["database"], "ready")
        self.assertEqual(info["fields"], fields)
        self.assertGreater(info["snapshot"]["objects"], 1_000_000)
        self.assertIn("min_", info["filters"])
        self.assertEqual(info["snapshot_date"], "2026-12-13")
        self.assertIn("reliability", info["orbit_tools"])

    def test_get_object_explains_empty_and_ambiguous_results(self):
        none = call("get_object", {"identifier": "Xyzzyplonk"})
        self.assertEqual(none["matches"], 0)
        self.assertIn("No catalog object", none["note"])
        io = call("get_object", {"identifier": "Io"})
        self.assertEqual(io["matches"], 2)
        self.assertIn("2 different objects", io["note"])
        self.assertEqual(io["snapshot_date"], "2026-12-13")
        self.assertNotIn("note", call("get_object", {"identifier": "Arrokoth"}))
        with self.assertRaises(Exception):
            call("get_object", {"identifier": "   "})

    def test_predict_orbit_warning_reaches_the_agent(self):
        r = call("predict_orbit", {"orbit": "2013 NH83", "utc": "2026-12-14T00:00:00Z"})
        self.assertEqual(r["reliability"]["level"], "unconstrained")
        self.assertIn("unconstrained", r["warning"])

    def test_catalog_tools(self):
        eris = call("get_object", {"identifier": "(136199) Eris"})
        self.assertEqual((eris["matches"], eris["records"][0]["name"]), (1, "Eris"))
        capped = call("search_catalog", {"filters": {"class": "TNO"}, "limit": 500})
        self.assertEqual((capped["returned"], len(capped["rows"]), capped["has_more"]), (100, 100, True))
        top = call("search_catalog", {"filters": {"class": "TNO"}, "order": "-q_au", "limit": 5})["rows"]
        page = call("search_catalog", {"filters": {"class": "TNO"}, "order": "-q_au", "limit": 3, "offset": 2})["rows"]
        self.assertEqual(page, top[2:])
        self.assertEqual([r["q_au"] for r in top], sorted((r["q_au"] for r in top), reverse=True))

    def test_search_catalog_notes(self):
        ranked = call("search_catalog", {"filters": {"class": "TNO", "gt_q_au": 50}, "order": "-q_au", "limit": 10})
        self.assertEqual(ranked["snapshot_date"], "2026-12-13")
        self.assertTrue(any("placeholders" in n for n in ranked["notes"]))
        self.assertIn("unconstrained", [r["orbit_quality"] for r in ranked["rows"]])
        real = call("search_catalog", {"filters": {"class": "TNO", "gt_q_au": 50, "max_condition_code": "5"},
                                       "order": "-q_au", "limit": 10})
        self.assertNotIn("unconstrained", [r["orbit_quality"] for r in real["rows"]])
        sizes = call("search_catalog", {"filters": {"class": "TNO"}, "order": "-diameter_km", "limit": 5})
        self.assertTrue(any("diameter_km is known for 13 of the 8,483" in n for n in sizes["notes"]))
        clash = call("search_catalog", {"filters": {"class": "TNO", "gt_q_au": 50, "lt_q_au": 40}})
        self.assertTrue(any("cannot both hold" in n for n in clash["notes"]))
        capped = call("search_catalog", {"filters": {"class": "TNO"}, "limit": 150})
        self.assertTrue(any("capped at 100" in n for n in capped["notes"]))
        nothing = call("search_catalog", {"filters": {"class": "Nonexistent"}})
        self.assertEqual(nothing["rows"], [])
        self.assertIn("Valid values", nothing["notes"][0])
        self.assertTrue(call("search_catalog", {"filters": {"class": "TNO"}, "limit": 5})["has_more"])
        self.assertFalse(call("search_catalog", {"filters": {"designation": "486958"}})["has_more"])

    def test_orbit_tools(self):
        p = call("predict_orbit", {"orbit": "486958", "utc": "2026-06-01T03:00:00Z", "observatory": "X05"})
        self.assertAlmostEqual(p["ra_deg"], 298.3647480121, places=5)
        hit = call("sky_match", {"ra_deg": 298.3647480121, "dec_deg": -19.1402808003,
                                 "utc": "2026-06-01T03:00:00Z", "observatory": "X05", "radius_arcsec": 1})
        self.assertEqual(hit["matches"][0]["name"], "Arrokoth")

    def test_bad_input_is_a_tool_error(self):
        with self.assertRaises(Exception) as caught:
            call("sky_match", {"ra_deg": 400, "dec_deg": 0, "utc": "2026-06-01T03:00:00Z",
                               "observatory": "X05", "radius_arcsec": 1})
        self.assertIn("RA must be in [0, 360)", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
