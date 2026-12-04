"""Unsplash result normalization for social image search."""

from app.services.unsplash_service import _normalize_results


def test_normalize_results_maps_regular_url():
    images = _normalize_results(
        {
            "results": [
                {
                    "description": "Mountain lake",
                    "alt_description": None,
                    "urls": {
                        "regular": "https://images.unsplash.com/photo-a",
                        "small": "https://images.unsplash.com/photo-a-sm",
                        "thumb": "https://images.unsplash.com/photo-a-th",
                    },
                    "user": {"name": "Ada"},
                }
            ]
        },
        num_results=10,
    )
    assert images == [
        {
            "title": "Mountain lake",
            "link": "https://images.unsplash.com/photo-a",
            "original": "https://images.unsplash.com/photo-a",
            "thumbnail": "https://images.unsplash.com/photo-a-sm",
            "source": "Unsplash / Ada",
        }
    ]


def test_normalize_results_respects_limit():
    payload = {
        "results": [
            {
                "alt_description": f"photo {i}",
                "urls": {"regular": f"https://images.unsplash.com/{i}"},
                "user": {},
            }
            for i in range(5)
        ]
    }
    assert len(_normalize_results(payload, num_results=2)) == 2
