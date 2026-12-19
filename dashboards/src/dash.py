"""A small builder for Grafana dashboard JSON, so dashboards are code, reviewed as diffs of Python
and regenerated deterministically (scripts/build-dashboards.sh; CI fails when the committed JSON
is out of date). No dependencies."""
import hashlib
import json

PROM = {"type": "prometheus", "uid": "prometheus"}
TEMPO = {"type": "tempo", "uid": "tempo"}
LOKI = {"type": "loki", "uid": "loki"}

RATE = "$__rate_interval"


class Dashboard:
    def __init__(self, uid, title, description, tags, folder_tags=()):
        self.uid, self.title, self.description = uid, title, description
        self.tags = ["platform", *tags]
        self.panels = []
        self.templating = []
        self._y = 0
        self._x = 0
        self._row_h = 0
        self._id = 0

    # layout: panels flow left to right in a 24-column grid, a row break starts a new line
    def row(self, title):
        self._newline()
        self._id += 1
        self.panels.append({"id": self._id, "type": "row", "title": title, "collapsed": False,
                            "gridPos": {"h": 1, "w": 24, "x": 0, "y": self._y}, "panels": []})
        self._y += 1

    def _newline(self):
        if self._x:
            self._y += self._row_h
            self._x, self._row_h = 0, 0

    def _place(self, w, h):
        if self._x + w > 24:
            self._newline()
        pos = {"h": h, "w": w, "x": self._x, "y": self._y}
        self._x += w
        self._row_h = max(self._row_h, h)
        if self._x >= 24:
            self._newline()
        return pos

    def _panel(self, kind, title, w, h, targets, desc="", ds=PROM, **extra):
        self._id += 1
        p = {"id": self._id, "type": kind, "title": title, "description": desc, "datasource": ds,
             "gridPos": self._place(w, h), "targets": targets}
        p.update(extra)
        self.panels.append(p)
        return p

    # targets
    @staticmethod
    def q(expr, legend="", instant=False, fmt=None, ref="A"):
        t = {"refId": ref, "datasource": PROM, "expr": expr, "legendFormat": legend, "instant": instant,
             "range": not instant}
        if fmt:
            t["format"] = fmt
        return t

    def stat(self, title, expr, unit="short", w=4, h=4, desc="", thresholds=None, decimals=None, color_mode="value"):
        defaults = {"unit": unit, "thresholds": thresholds or _steps(("green", None))}
        if decimals is not None:
            defaults["decimals"] = decimals
        return self._panel("stat", title, w, h, [self.q(expr, instant=True)], desc,
                           fieldConfig={"defaults": defaults, "overrides": []},
                           options={"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                                    "colorMode": color_mode, "graphMode": "area", "textMode": "auto"})

    def ts(self, title, targets, unit="short", w=12, h=8, desc="", stack=False, thresholds=None, min_=None):
        if isinstance(targets, str):
            targets = [self.q(targets)]
        for i, t in enumerate(targets):
            t["refId"] = chr(65 + i)
        custom = {"drawStyle": "line", "lineWidth": 1, "fillOpacity": 15 if stack else 8, "showPoints": "never",
                  "stacking": {"mode": "normal" if stack else "none", "group": "A"}}
        defaults = {"unit": unit, "custom": custom, "thresholds": thresholds or _steps(("green", None))}
        if min_ is not None:
            defaults["min"] = min_
        return self._panel("timeseries", title, w, h, targets, desc,
                           fieldConfig={"defaults": defaults, "overrides": []},
                           options={"legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "max"]},
                                    "tooltip": {"mode": "multi", "sort": "desc"}})

    def bars(self, title, expr, legend, unit="short", w=8, h=8, desc=""):
        return self._panel("bargauge", title, w, h, [self.q(expr, legend, instant=True)], desc,
                           fieldConfig={"defaults": {"unit": unit, "thresholds": _steps(("blue", None))}, "overrides": []},
                           options={"displayMode": "gradient", "orientation": "horizontal", "showUnfilled": True,
                                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}})

    def table(self, title, exprs, w=12, h=8, desc="", rename=None, unit_overrides=None, sort=None):
        targets = []
        for i, e in enumerate(exprs):
            t = self.q(e, instant=True, fmt="table", ref=chr(65 + i))
            targets.append(t)
        transforms = [{"id": "merge", "options": {}}] if len(exprs) > 1 else []
        organize = {"excludeByName": {"Time": True}, "renameByName": rename or {}}
        transforms.append({"id": "organize", "options": organize})
        overrides = []
        for name, unit in (unit_overrides or {}).items():
            overrides.append({"matcher": {"id": "byName", "options": name}, "properties": [{"id": "unit", "value": unit}]})
        opts = {"showHeader": True}
        if sort:
            opts["sortBy"] = [{"displayName": sort, "desc": True}]
        return self._panel("table", title, w, h, targets, desc, transformations=transforms,
                           fieldConfig={"defaults": {}, "overrides": overrides}, options=opts)

    def nodegraph(self, title, w=12, h=9, desc=""):
        t = {"refId": "A", "datasource": TEMPO, "queryType": "serviceMap"}
        return self._panel("nodeGraph", title, w, h, [t], desc, ds=TEMPO)

    def traces(self, title, traceql, w=24, h=8, desc=""):
        t = {"refId": "A", "datasource": TEMPO, "queryType": "traceql", "query": traceql, "limit": 20, "tableType": "traces"}
        return self._panel("table", title, w, h, [t], desc, ds=TEMPO)

    def logs(self, title, logql, w=24, h=8, desc=""):
        t = {"refId": "A", "datasource": LOKI, "expr": logql, "queryType": "range"}
        return self._panel("logs", title, w, h, [t], desc, ds=LOKI,
                           options={"showTime": True, "wrapLogMessage": True, "sortOrder": "Descending"})

    def text(self, content, w=24, h=3):
        self._id += 1
        self.panels.append({"id": self._id, "type": "text", "title": "", "gridPos": self._place(w, h),
                            "options": {"mode": "markdown", "content": content}})

    def var_query(self, name, label, query, include_all=True, multi=True):
        self.templating.append({"name": name, "label": label, "type": "query", "datasource": PROM,
                                "query": {"query": query, "refId": "v"}, "refresh": 2, "includeAll": include_all,
                                "multi": multi, "allValue": ".+", "current": {"selected": True, "text": "All", "value": "$__all"},
                                "sort": 1})

    def var_text(self, name, label, default):
        self.templating.append({"name": name, "label": label, "type": "textbox", "query": default,
                                "current": {"text": default, "value": default}, "options": []})

    def build(self):
        self._newline()
        return {"uid": self.uid, "title": self.title, "description": self.description, "tags": self.tags,
                "schemaVersion": 41, "version": 1, "editable": False, "graphTooltip": 1, "timezone": "browser",
                "refresh": "30s", "time": {"from": "now-6h", "to": "now"}, "templating": {"list": self.templating},
                "annotations": {"list": []}, "links": [], "panels": self.panels,
                "id": None}


def _steps(*steps):
    return {"mode": "absolute", "steps": [{"color": c, "value": v} for c, v in steps]}


def steps(*s):
    return _steps(*s)


def dump(dashboard):
    return json.dumps(dashboard.build(), indent=2, sort_keys=True) + "\n"
