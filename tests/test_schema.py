import unittest

from harness.schema import validate

SCHEMA = {
    "type": "object",
    "properties": {
        "path": {"type": "string", "minLength": 1},
        "count": {"type": "integer", "minimum": 1, "maximum": 5},
        "mode": {"type": "string", "enum": ["fast", "safe"]},
    },
    "required": ["path"],
    "additionalProperties": False,
}


class SchemaTest(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(validate({"path": "a.txt", "count": 2, "mode": "fast"}, SCHEMA), [])

    def test_missing_required(self):
        errors = validate({}, SCHEMA)
        self.assertTrue(any("missing required" in e for e in errors))

    def test_wrong_type(self):
        errors = validate({"path": 1}, SCHEMA)
        self.assertTrue(any("expected string" in e for e in errors))

    def test_bool_is_not_integer(self):
        errors = validate({"path": "a", "count": True}, SCHEMA)
        self.assertTrue(any("expected integer" in e for e in errors))

    def test_enum_and_bounds(self):
        self.assertTrue(validate({"path": "a", "mode": "turbo"}, SCHEMA))
        self.assertTrue(validate({"path": "a", "count": 9}, SCHEMA))

    def test_additional_properties(self):
        errors = validate({"path": "a", "extra": 1}, SCHEMA)
        self.assertTrue(any("unexpected property" in e for e in errors))
