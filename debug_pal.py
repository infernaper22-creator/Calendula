from server.app import event_engine, master_data

print("========== MASTER DATABASE DEBUG ==========")
print("MASTER_MDB_PATH:", master_data.MASTER_MDB_PATH)
print("EXISTS:", master_data.MASTER_MDB_PATH.is_file())

print("\n========== CARD EVENTS TEST ==========")

tests = [
    (830137001, "女神たちの休息"),
    (830137002, "真似び学ぶ三女神"),
    (830137003, "三女神の気分転換トレーニング"),
    (830137004, "たった2つの預け先"),
    (830137005, "偉大なる者と旅を"),
    (830137006, "まるで魔法使いのように"),
    (830137007, "旋風の如き強さは"),
    (830137020, "三女神から、彼女たちへ"),
    (830137021, "彼女たちから、あなたたちへ"),
    (830137030, "果てしなき物語"),
    (830137031, "いつか大輪に咲く君たちへ"),
    (830137032, "女神さま、ひとやすみ"),
]

if not master_data.MASTER_MDB_PATH.is_file():
    print("\nERROR: No se encuentra master.mdb.")
else:
    for sid, expected_name in tests:
        title, ev = event_engine.event_by_story_id(30137, sid)

        print(
            f"SID={sid} | "
            f"EXPECTED={expected_name!r} | "
            f"FOUND={title!r} | "
            f"SUCCESS={ev is not None}"
        )