"""Standard synthetic storage topology used by the demo station."""

DEMO_DEVICE_ID = "DEMO-01"
DEMO_GROUPS = (14, 14, 14, 14, 7, 7, 7, 7, 4, 4)
DEMO_HEIGHTS = (50, 50, 50, 50, 110, 110, 110, 110, 200, 200)


def demo_position(column, row):
    return {
        "device_id": DEMO_DEVICE_ID,
        "column": column,
        "row": row,
        "max_height_mm": DEMO_HEIGHTS[column - 1],
        "display_column": column,
        "display_row": row,
    }
