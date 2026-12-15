import sqlite3

db = r"D:\Steam\steamapps\common\UmamusumePrettyDerby\UmamusumePrettyDerby_Data\Persistent\master\master.mdb"
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

tables = [
    "chara_data_group",
    "chara_type",
    "home_character_type",
    "announce_character",
]

with open("trainer_notes_tablas_catalogo.txt", "w", encoding="utf-8") as f:
    for table in tables:
        exists = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,)
        ).fetchone()

        f.write(f"\n========== {table} ==========\n")

        if not exists:
            f.write("NO EXISTE\n")
            continue

        columns = con.execute(
            f"PRAGMA table_info([{table}])"
        ).fetchall()

        f.write("COLUMNAS:\n")
        for col in columns:
            f.write(f"{col[0]}: {col[1]} ({col[2]})\n")

        count = con.execute(
            f"SELECT COUNT(*) FROM [{table}]"
        ).fetchone()[0]

        f.write(f"\nTOTAL REGISTROS: {count}\n")
        f.write("DATOS:\n")

        rows = con.execute(
            f"SELECT * FROM [{table}] LIMIT 100"
        ).fetchall()

        for row in rows:
            f.write(repr(row) + "\n")

con.close()
print("Archivo generado: trainer_notes_tablas_catalogo.txt")
