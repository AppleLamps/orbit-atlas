def apply(c):
    special = {
        50788063: [
            "1I",
            "1I/Oumuamua",
            "1I/'Oumuamua",
            "ʻOumuamua",
            "Oumuamua",
            "A/2017 U1",
            "C/2017 U1",
        ],
        1003639: ["2I", "2I/Borisov", "C/2019 Q4"],
        1004083: ["3I", "3I/ATLAS", "C/2025 N1"],
    }
    for i, labels in special.items():
        c.execute("update objects set kind='interstellar' where id=?", (i,))
        for name in labels:
            c.execute("insert or ignore into aliases values(?,?,'IAU')", (name, i))
    for label, i in c.execute(
        "select alias,id from aliases where role='SBDB'"
    ).fetchall():
        if " (" in label:
            c.execute(
                "insert or ignore into aliases values(?,?,'SBDB')",
                (label.split(" (")[0], i),
            )


if __name__ == "__main__":
    import sqlite3

    with sqlite3.connect("solar_system.sqlite") as c:
        apply(c)
