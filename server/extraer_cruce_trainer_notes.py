import sqlite3

db = r"D:\Steam\steamapps\common\UmamusumePrettyDerby\UmamusumePrettyDerby_Data\Persistent\master\master.mdb"
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)

with open("trainer_notes_cruce_personajes.txt", "w", encoding="utf-8") as f:

    # 1. Todos los personajes y sus fechas/categorías
    f.write("========== CHARA_DATA: TODOS LOS PERSONAJES ==========\n")
    rows = con.execute("""
        SELECT id, start_date, chara_category, love_rank_limit
        FROM chara_data
        ORDER BY id
    """).fetchall()
    for row in rows:
        f.write(repr(row) + "\n")

    # 2. Cartas agrupadas por personaje
    f.write("\n========== CARD_DATA: CARTAS POR PERSONAJE ==========\n")
    rows = con.execute("""
        SELECT chara_id, COUNT(*), MIN(id), MAX(id),
               GROUP_CONCAT(id, ',')
        FROM card_data
        GROUP BY chara_id
        ORDER BY chara_id
    """).fetchall()
    for row in rows:
        f.write(repr(row) + "\n")

    # 3. Vestuarios específicos de cada personaje
    f.write("\n========== DRESS_DATA: RESUMEN POR PERSONAJE ==========\n")
    rows = con.execute("""
        SELECT chara_id, COUNT(*),
               SUM(CASE WHEN use_home = 1 THEN 1 ELSE 0 END),
               GROUP_CONCAT(id, ',')
        FROM dress_data
        WHERE chara_id != 0
        GROUP BY chara_id
        ORDER BY chara_id
    """).fetchall()
    for row in rows:
        f.write(repr(row) + "\n")

    # 4. Vestuarios que pueden utilizarse en Home
    f.write("\n========== DRESS_DATA: USE_HOME = 1 ==========\n")
    rows = con.execute("""
        SELECT id, chara_id, have_mini, general_purpose,
               costume_type, disp_order, start_time, end_time
        FROM dress_data
        WHERE use_home = 1
        ORDER BY chara_id, disp_order, id
    """).fetchall()
    for row in rows:
        f.write(repr(row) + "\n")

    # 5. Tablas maestras cuyo nombre puede estar relacionado
    f.write("\n========== TABLAS RELACIONADAS ==========\n")
    rows = con.execute("""
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND (
            name LIKE '%chara%'
            OR name LIKE '%note%'
            OR name LIKE '%profile%'
            OR name LIKE '%trainer%'
          )
        ORDER BY name
    """).fetchall()
    for row in rows:
        f.write(row[0] + "\n")

con.close()
print("Archivo generado: trainer_notes_cruce_personajes.txt")
