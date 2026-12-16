# Test cases for sql-injection.yml; run with: semgrep --test policies/semgrep
def examples(conn, item):
    # ruleid: sql-built-with-string-formatting
    conn.execute(f"SELECT * FROM orders WHERE item = '{item}'")
    # ruleid: sql-built-with-string-formatting
    conn.execute("SELECT * FROM orders WHERE item = '%s'" % item)
    # ruleid: sql-built-with-string-formatting
    conn.execute("SELECT * FROM orders WHERE item = '{}'".format(item))
    # ruleid: sql-built-with-string-formatting
    conn.execute("SELECT * FROM orders WHERE item = '" + item + "'")
    # ok: sql-built-with-string-formatting
    conn.execute("SELECT * FROM orders WHERE item = ?", (item,))
