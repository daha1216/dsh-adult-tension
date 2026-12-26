"""Shared SQL predicates for optional partial indexes and their queries."""

# SQLite matches index predicates literally. The JSON writers use unescaped
# ASCII for these names. Decode candidates to check the actual fields.
MARKED_FACT_SQL = """instr(data, '"milestone"') > 0"""
INTIMATE_MILESTONE_SQL = """kind='milestone' AND instr(payload, '"intimate:') > 0"""
