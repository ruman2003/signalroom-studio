from studio.youtube_radar import prioritize, TOPIC


def test_ranking_tracks_changes_and_handles_unknowns():
    previous = {
        "checked_at": 1000,
        "videos": [dict(id="a", views=1000, metric_source="youtube_feed")],
    }
    current = [
        dict(
            id="a",
            views=2000,
            metric_source="youtube_feed",
            subscribers=2000000,
            chart_ranks={"in": 1},
        ),
        dict(id="b", views=None),
    ]
    ranked = prioritize(current, previous, 4600)
    assert ranked[0]["id"] == "a" and ranked[0]["views_per_hour"] == 1000
    assert ranked[1]["views_per_hour"] is None
    assert TOPIC.search("FIRST GTA VI STREAM") and not TOPIC.search("GTA V #172")
