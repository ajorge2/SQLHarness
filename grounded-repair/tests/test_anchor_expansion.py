from __future__ import annotations

import unittest

from scripts.prepare_join_confidence_repair import referenced_physical_fields


class AnchorExpansionTests(unittest.TestCase):
    def test_referenced_fields_resolve_physical_table_aliases(self) -> None:
        database = {
            "tables": {
                "schools": {
                    "columns": [
                        {"name": "CDSCode"},
                        {"name": "School"},
                        {"name": "County"},
                    ]
                },
                "frpm": {
                    "columns": [
                        {"name": "CDSCode"},
                        {"name": "Enrollment (K-12)"},
                    ]
                },
            }
        }
        sql = """
            SELECT s.School, f."Enrollment (K-12)"
            FROM schools AS s
            JOIN frpm AS f ON f.CDSCode = s.CDSCode
            WHERE s.County = 'Alameda'
        """

        fields = set(referenced_physical_fields(sql, database))

        self.assertEqual(
            fields,
            {
                ("schools", "School"),
                ("schools", "CDSCode"),
                ("schools", "County"),
                ("frpm", "CDSCode"),
                ("frpm", "Enrollment (K-12)"),
            },
        )

    def test_unqualified_field_resolves_when_unique(self) -> None:
        database = {
            "tables": {
                "member": {"columns": [{"name": "member_id"}, {"name": "position"}]},
                "expense": {"columns": [{"name": "expense_id"}, {"name": "cost"}]},
            }
        }

        fields = referenced_physical_fields(
            "SELECT position, cost FROM member, expense", database
        )

        self.assertEqual(set(fields), {("member", "position"), ("expense", "cost")})


if __name__ == "__main__":
    unittest.main()
