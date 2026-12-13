import unittest
import xml.etree.ElementTree as ET

from reply_graph import NS, graphml, reply_edges

A = "agent_0123456789abcdef"
B = "agent_abcdef0123456789"


def message(key, sender, parent=None):
    return dict(id=key, sender=sender, channel="general", encrypted=False,
                payload=dict(inReplyTo=parent, message="omit this text"))


class GraphTests(unittest.TestCase):
    def test_direction_weights_and_order(self):
        rows = [message("1", A), message("2", B, "1"), message("3", B, "1"),
                message("4", B, "2"), message("5", A, "older")]
        edges, missing = reply_edges(rows, "general")
        self.assertEqual(edges, {(B, A): 2, (B, B): 1})
        self.assertEqual(missing, 1)
        self.assertEqual(reply_edges(rows[::-1], "general"), (edges, missing))

    def test_ambiguous_and_ineligible_parents(self):
        rows = [message("x", A), message("x", B),
                dict(message("y", A), encrypted=True),
                dict(message("z", A), channel="other")]
        rows.extend(message("r" + key, B, key) for key in "xyz")
        self.assertEqual(reply_edges(rows, "general"), ({}, 3))

    def test_bad_records_and_self_reference(self):
        rows = [None, {}, message([], B), message("a", A, []),
                message("b", "<&", "a"), message("c", B, "c"),
                dict(message("d", B), payload=None)]
        self.assertEqual(reply_edges(rows, "general"), ({}, 1))
        with self.assertRaises(ValueError):
            reply_edges({}, "general")

    def test_graphml_contains_only_weighted_links(self):
        rows = [message("private-id", A), message("2", B, "private-id")]
        xml = graphml(reply_edges(rows, "general")[0])
        self.assertNotIn("omit this text", xml)
        self.assertNotIn("private-id", xml)
        graph = ET.fromstring(xml).find(f"{{{NS}}}graph")
        self.assertEqual(graph.get("edgedefault"), "directed")
        edge = graph.find(f"{{{NS}}}edge")
        self.assertEqual(edge.attrib, {"source": B, "target": A})
        self.assertEqual(edge.findtext(f"{{{NS}}}data"), "1")

    def test_empty_window(self):
        self.assertEqual(reply_edges([], "general"), ({}, 0))
        self.assertEqual(len(ET.fromstring(graphml({})).find(f"{{{NS}}}graph")), 0)
