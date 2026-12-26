"""Small inline SVG charts. Colours come from classes in app.css so that both themes work."""

import html
import math
from datetime import date, datetime, timedelta


def local_day(at):
    return datetime.fromisoformat(at).astimezone().date()


def short_date(day):
    return f"{day.day} {day:%b}"


def ring(done, total):
    length = 2 * math.pi * 50
    arc = ""
    if done and total:
        arc = (f'<circle class="ring-fill" cx="60" cy="60" r="50" transform="rotate(-90 60 60)" '
               f'stroke-dasharray="{length * done / total:.1f} {length:.1f}"/>')
    return f'''<svg class="ring" viewBox="0 0 120 120" role="img" aria-label="{done} of {total} requests completed">
<circle class="ring-track" cx="60" cy="60" r="50"/>{arc}
<text class="ring-value" x="60" y="63" text-anchor="middle">{done} of {total}</text>
<text class="ring-label" x="60" y="79" text-anchor="middle">completed</text></svg>'''


def bars(rows):
    """Horizontal bars. Every bar has its name and number as text."""
    top = max([value for _, value, _ in rows] + [1])
    items = "".join(
        f'<li><span>{html.escape(name)}</span><strong>{value}</strong>'
        f'<svg width="100%" height="10" aria-hidden="true"><rect class="bar-track" width="100%" height="10"/>'
        f'<rect class="{style}" width="{100 * value / top:.1f}%" height="10"/></svg></li>'
        for name, value, style in rows
    )
    return f'<ul class="bars">{items}</ul>'


def running_total(days, start, end):
    """[(day, total)] for each day the total changed, covering start to end."""
    points = [(start, sum(day <= start for day in days))]
    for day in sorted(set(days)):
        if start < day <= end:
            points.append((day, sum(other <= day for other in days)))
    return points


def smooth(points):
    """An SVG path through every point. It never overshoots, so a running total never seems to dip or go too high."""
    slopes = [(y1 - y0) / (x1 - x0) for (x0, y0), (x1, y1) in zip(points, points[1:])]
    # The harmonic mean of the slopes on each side. It is flat where the total levels off.
    middle = [2 * a * b / (a + b) if a * b > 0 else 0 for a, b in zip(slopes, slopes[1:])]
    tangents = [slopes[0], *middle, slopes[-1]] if slopes else []
    path = f"M{points[0][0]:.1f} {points[0][1]:.1f}"
    for (x0, y0), (x1, y1), t0, t1 in zip(points, points[1:], tangents, tangents[1:]):
        third = (x1 - x0) / 3
        path += f"C{x0 + third:.1f} {y0 + t0 * third:.1f} {x1 - third:.1f} {y1 - t1 * third:.1f} {x1:.1f} {y1:.1f}"
    return path


def over_time(sent, completed, today=None):
    """Running totals of dated requests, with a table. None when there is only one day to show."""
    today = today or date.today()
    days = sent + completed
    if not days or min(days) >= today:
        return None
    start = min(days)
    span = (today - start).days
    series = [("sent", running_total(sent, start, today)), ("completed", running_total(completed, start, today))]
    top = max(points[-1][1] for _, points in series)
    step = max(1, math.ceil(top / 4))
    top = step * math.ceil(top / step)
    changes = sorted({day for _, points in series for day, _ in points})

    def value(points, day):
        return [total for changed, total in points if changed <= day][-1]

    def draw(width, height, style):
        left, right, upper, lower = 28, width - 92, 12, height - 26

        def x(day):
            return left + (day - start).days / span * (right - left)

        def y(total):
            return lower - total / top * (lower - upper)

        parts = [
            f'<line class="grid" x1="{left}" x2="{right}" y1="{y(n):.1f}" y2="{y(n):.1f}"/>'
            f'<text class="tick" x="{left - 9}" y="{y(n) + 4:.1f}" text-anchor="end">{n}</text>'
            for n in range(0, top + 1, step)
        ]
        ticks = [start] + ([start + timedelta(days=span // 2)] if span >= 4 else []) + [today]
        for index, day in enumerate(ticks):
            anchor = "start" if index == 0 else "middle"
            parts.append(f'<text class="tick" x="{x(day):.1f}" y="{height - 5}" text-anchor="{anchor}">{short_date(day)}</text>')
        ends = {name: y(points[-1][1]) for name, points in series}
        if ends["completed"] - ends["sent"] < 34:  # Keep the two labels apart when the lines meet.
            middle = (ends["completed"] + ends["sent"]) / 2
            middle = min(max(middle, upper + 17), lower - 17)
            ends = {"sent": middle - 17, "completed": middle + 17}
        for name, points in series:
            places = [(x(day), y(total)) for day, total in points]
            if points[-1][0] < today:
                places.append((right, places[-1][1]))
            parts.append(f'<path class="line {name}" d="{smooth(places)}"/>')
            last = right
            for across, up in reversed(places[:-1]):  # Points too close to tell apart share a dot.
                if last - across >= 14:
                    parts.append(f'<circle class="dot {name}" cx="{across:.1f}" cy="{up:.1f}" r="4"/>')
                    last = across
            parts.append(f'<circle class="dot {name}" cx="{right}" cy="{places[-1][1]:.1f}" r="5"/>'
                         f'<text class="end" x="{right + 11}" y="{ends[name] + 1:.1f}"><tspan>{points[-1][1]}</tspan>'
                         f'<tspan x="{right + 11}" dy="15">{name}</tspan></text>')
        for index, day in enumerate(changes):
            until = changes[index + 1] if index + 1 < len(changes) else today
            tip = f"{short_date(day)}: {value(series[0][1], day)} sent, {value(series[1][1], day)} completed"
            parts.append(f'<rect class="hover" x="{x(day):.1f}" y="{upper}" width="{max(x(until) - x(day), 6):.1f}" '
                         f'height="{lower - upper}"><title>{tip}</title></rect>')
        label = (f"Running totals from {short_date(start)} to {short_date(today)}: "
                 f"{series[0][1][-1][1]} sent and {series[1][1][-1][1]} completed.")
        return f'<svg class="chart {style}" viewBox="0 0 {width} {height}" role="img" aria-label="{label}">{"".join(parts)}</svg>'

    rows = "".join(
        f"<tr><th scope=\"row\">{short_date(day)}</th><td>{value(series[0][1], day)}</td><td>{value(series[1][1], day)}</td></tr>"
        for day in changes
    )
    return f'''{draw(330, 210, "narrow")}{draw(640, 250, "wide")}
<details class="more"><summary>Show as a table</summary><table><thead><tr><th scope="col">Date</th>
<th scope="col">Total sent</th><th scope="col">Total completed</th></tr></thead><tbody>{rows}</tbody></table></details>'''
