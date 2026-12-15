"""Validate event/gacha art metadata. Run from repository root."""
from admin_panel.ops import events, gacha

banners = gacha._banner_catalog()
assert banners, "No gacha banners found"
assert all(isinstance(b.get("pickups"), list) for b in banners)
assert all(len(b["pickups"]) <= 3 for b in banners), "A broad pool leaked into banner art"

catalog = events._catalog()
story = next((x for x in catalog["story"] if x["id"] == 1023), None)
assert story and story["label"] == "Leap into a New World!", story
assert story["icon_kind"] == "storyevent" and story["icon_id"] == 1023, story
assert story["featured_chara_id"] > 0, story
for gid, expected_name, expected_image in [
    (50011, "Release Bracket 1 3★ Guaranteed New Year Scout", 150011),
    (50012, "Release Bracket 1 SSR Guaranteed New Year Scout", 150012),
]:
    banner = next((x for x in banners if x["id"] == gid), None)
    assert banner and banner["name"] == expected_name and banner["banner_image_id"] == expected_image, banner
    assert banner["broad_pool"] and not banner["pickups"], banner
    assert banner["preview_only"] and len(banner["preview_pickups"]) == 3, banner
    assert banner["start"] > 0 and banner["end"] > banner["start"], banner
transfer = next((x for x in catalog["transfer"] if x["id"] == 18), None)
assert transfer and transfer["logo_id"] == 1 and transfer["bg_sub_id"] == 1110, transfer
print({"ok": True, "banners": len(banners), "banners_with_pickup_art": sum(bool(b["pickups"] or b["preview_pickups"]) for b in banners),
       "story_1023": story, "banner_50011": next(x for x in banners if x["id"] == 50011),
       "banner_50012": next(x for x in banners if x["id"] == 50012), "transfer_18": transfer})
