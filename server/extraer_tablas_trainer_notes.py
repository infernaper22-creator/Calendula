import sqlite3

db = r"D:\Steam\steamapps\common\UmamusumePrettyDerby\UmamusumePrettyDerby_Data\Persistent\master\master.mdb"
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

tables = [
    "chara_data",
    "dress_data",
    "chara_profile",
    "card_data",
    "card_rarity",
    "chara",
]

with open("trainer_notes_tablas_relacionadas.txt", "w", encoding="utf-8") as f:
    for table in tables:
        exists = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table,)
        ).fetchone()

        if not exists:
            f.write(f"\n========== {table}: NO EXISTE ==========\n")
            continue

        f.write(f"\n========== {table} ==========\n")

        columns = con.execute(f"PRAGMA table_info([{table}])").fetchall()
        f.write("COLUMNAS:\n")
        for col in columns:
            f.write(f"{col[0]}: {col[1]} ({col[2]})\n")

        f.write("\nREGISTROS:\n")
        rows = con.execute(f"SELECT * FROM [{table}] LIMIT 15").fetchall()
        for row in rows:
            f.write(repr(row) + "\n")

con.close()
print("Archivo generado: trainer_notes_tablas_relacionadas.txt")
