import sqlite3

db = r"D:\Steam\steamapps\common\UmamusumePrettyDerby\UmamusumePrettyDerby_Data\Persistent\master\master.mdb"

con = sqlite3.connect(db)
cur = con.cursor()

print("========== COLUMNAS DE CHARA_DATA ==========")
cur.execute("PRAGMA table_info(chara_data)")

for col in cur.fetchall():
    print(col)

print("\n========== REGISTROS DE CHARA_DATA ==========")
cur.execute("SELECT * FROM chara_data ORDER BY 1")

for row in cur.fetchall():
    print(row)

con.close()
