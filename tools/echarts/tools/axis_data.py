from math import isfinite


def parse_axis_data(axis: str, data: str) -> tuple[list[str], list[int | float]]:
    if not axis or not axis.strip():
        raise ValueError("Please input x_axis")
    if not data or not data.strip():
        raise ValueError("Please input data")

    labels = axis.split(";")
    values = data.split(";")
    if len(labels) != len(values):
        raise ValueError("Please provide one x-axis label for each data value")

    try:
        if all(value.isdigit() for value in values):
            return labels, [int(value) for value in values]
        numbers = [float(value) for value in values]
        if not all(isfinite(value) for value in numbers):
            raise ValueError
    except ValueError as exc:
        raise ValueError("Please input valid numbers separated by ';'") from exc
    return labels, numbers
