#!/usr/bin/env python3
"""Generate the multi-region DR diagram from one spec.

Outputs (next to this script): architecture.drawio (editable, uses draw.io's AWS icon library),
architecture.svg and architecture.png (self-drawn AWS-style icons; PNG needs `rsvg-convert`).
"""
import html
import os
import shutil
import subprocess

OUT = os.path.dirname(os.path.abspath(__file__))
W, H = 1780, 1190
CARD_H = 58

NET, COMPUTE, GENERIC = "#8C4FFF", "#ED7100", "#232F3E"
STORAGE, DATABASE, SECURITY, INTEG, DEVTOOLS = "#7AA116", "#C925D1", "#DD344C", "#E7157B", "#3B48CC"

# id: (cx, cy, name, subtitle (str or list), colour, icon, draw.io icon, width)
NODES = {
    "users":   (65, 100, "Users", "browser", GENERIC, "users", "mxgraph.aws4.users", 110),
    "r53":     (775, 100, "Route 53", ["failover routing, TTL 60 s", "health checks every 10 s"], NET, "r53", "mxgraph.aws4.route_53", 230),
    "alb_a":   (190, 250, "ALB", "HTTP :80, /health check", NET, "alb", "mxgraph.aws4.application_load_balancer", 210),
    "ec2_a":   (190, 420, "EC2 Auto Scaling group", ["min 2, desired 2, max 6", "full capacity, 2 AZs"], COMPUTE, "ec2", "mxgraph.aws4.ec2", 210),
    "s3_a":    (600, 300, "S3 data bucket", "versioned, CRR source", STORAGE, "s3", "mxgraph.aws4.s3", 210),
    "ddb_a":   (600, 420, "DynamoDB", ["global table replica", "writes accepted"], DATABASE, "ddb", "mxgraph.aws4.dynamodb", 210),
    "aur_a":   (600, 540, "Aurora MySQL", ["primary cluster", "global database writer"], DATABASE, "aurora", "mxgraph.aws4.aurora", 210),
    "alb_b":   (1290, 250, "ALB (standby)", "HTTP :80, /health check", NET, "alb", "mxgraph.aws4.application_load_balancer", 210),
    "ec2_b":   (1290, 420, "EC2 Auto Scaling group", ["min 1, desired 1, max 6", "warm standby, scales on failover"], COMPUTE, "ec2", "mxgraph.aws4.ec2", 210),
    "s3_b":    (950, 300, "S3 replica bucket", "versioned, CRR target", STORAGE, "s3", "mxgraph.aws4.s3", 210),
    "ddb_b":   (950, 420, "DynamoDB", ["global table replica", "writes accepted"], DATABASE, "ddb", "mxgraph.aws4.dynamodb", 210),
    "aur_b":   (950, 540, "Aurora MySQL", ["secondary cluster", "read-only replica"], DATABASE, "aurora", "mxgraph.aws4.aurora", 210),
    "stacks":  (775, 735, "CloudFormation StackSets", ["one template, two regions", "Role = Primary or Secondary"], INTEG, "stacks", "mxgraph.aws4.cloudformation", 260),
    "alarm":   (190, 845, "CloudWatch alarm", ["Route 53 health check", "status below 1 (us-east-1)"], INTEG, "cw", "mxgraph.aws4.cloudwatch_2", 210),
    "eb_a":    (470, 845, "EventBridge", ["rule in us-east-1", "forwards to eu-west-1"], INTEG, "eb", "mxgraph.aws4.eventbridge", 210),
    "eb_b":    (750, 845, "EventBridge", ["default bus in eu-west-1", "rule matches the alarm"], INTEG, "eb", "mxgraph.aws4.eventbridge", 210),
    "runbook": (1290, 845, "Lambda failover runbook", ["scale ASG, promote Aurora", "checks health first"], COMPUTE, "lambda", "mxgraph.aws4.lambda", 210),
    "sns":     (1620, 845, "SNS topic", "on-call notification", INTEG, "sns", "mxgraph.aws4.sns", 210),
    "backup":  (1620, 300, "AWS Backup", ["daily + weekly plans", "copies to eu-west-1 vault"], STORAGE, "backup", "mxgraph.aws4.backup", 210),
}
INTERNET = None

GROUPS = [  # id, label, x, y, w, h, kind
    ("rA", "us-east-1 | PRIMARY region: full stack", 30, 150, 720, 520, "cloud"),
    ("rB", "eu-west-1 | SECONDARY region: warm standby", 800, 150, 640, 520, "cloud"),
    ("auto", "Failover automation: alarm in us-east-1, runbook in eu-west-1", 20, 775, 1730, 125, "zone"),
]

AZ_LABELS = []

TUN = "tunnel"
EDGES = [
    dict(pts=[(120, 100), (660, 100)], kind="main", arrow="end", src=("users", "r"), dst=("r53", "l")),
    dict(pts=[(775, 137), (775, 250)], kind="main", arrow="none", src=("r53", "b"), dst=None),
    dict(pts=[(775, 250), (295, 250)], kind="main", arrow="end", src=None, dst=("alb_a", "r")),
    dict(pts=[(775, 250), (1185, 250)], kind="alt", arrow="end", src=None, dst=("alb_b", "l")),
    dict(pts=[(190, 279), (190, 383)], kind="main", arrow="end", src=("alb_a", "b"), dst=("ec2_a", "t")),
    dict(pts=[(295, 420), (375, 420)], kind="main", arrow="none", src=("ec2_a", "r"), dst=None),
    dict(pts=[(375, 300), (375, 540)], kind="main", arrow="none"),
    dict(pts=[(375, 300), (495, 300)], kind="main", arrow="end", src=None, dst=("s3_a", "l")),
    dict(pts=[(375, 420), (495, 420)], kind="main", arrow="end", src=None, dst=("ddb_a", "l")),
    dict(pts=[(375, 540), (495, 540)], kind="main", arrow="end", src=None, dst=("aur_a", "l")),
    dict(pts=[(1290, 279), (1290, 383)], kind="main", arrow="end", src=("alb_b", "b"), dst=("ec2_b", "t")),
    dict(pts=[(1185, 420), (1120, 420)], kind="main", arrow="none", src=("ec2_b", "l"), dst=None),
    dict(pts=[(1120, 300), (1120, 540)], kind="main", arrow="none"),
    dict(pts=[(1120, 300), (1055, 300)], kind="main", arrow="end", src=None, dst=("s3_b", "r")),
    dict(pts=[(1120, 420), (1055, 420)], kind="main", arrow="end", src=None, dst=("ddb_b", "r")),
    dict(pts=[(1120, 540), (1055, 540)], kind="main", arrow="end", src=None, dst=("aur_b", "r")),
    dict(pts=[(705, 300), (845, 300)], kind=TUN, arrow="end", src=("s3_a", "r"), dst=("s3_b", "l")),
    dict(pts=[(705, 420), (845, 420)], kind=TUN, arrow="both", src=("ddb_a", "r"), dst=("ddb_b", "l")),
    dict(pts=[(705, 540), (845, 540)], kind=TUN, arrow="end", src=("aur_a", "r"), dst=("aur_b", "l")),
    dict(pts=[(700, 706), (700, 672)], kind="alt", arrow="end"),
    dict(pts=[(850, 706), (850, 672)], kind="alt", arrow="end"),
    dict(pts=[(295, 845), (365, 845)], kind="main", arrow="end", src=("alarm", "r"), dst=("eb_a", "l")),
    dict(pts=[(575, 845), (645, 845)], kind="main", arrow="end", src=("eb_a", "r"), dst=("eb_b", "l")),
    dict(pts=[(855, 845), (1185, 845)], kind="main", arrow="end", src=("eb_b", "r"), dst=("runbook", "l")),
    dict(pts=[(1395, 845), (1515, 845)], kind="main", arrow="end", src=("runbook", "r"), dst=("sns", "l")),
    dict(pts=[(1290, 808), (1290, 457)], kind="main", arrow="end", src=("runbook", "t"), dst=("ec2_b", "b")),
    dict(pts=[(1230, 808), (1230, 700), (950, 700), (950, 577)], kind="main", arrow="end", src=None, dst=("aur_b", "b")),
]

EDGE_TEXTS = [  # text, x, y, anchor
    ("app.example.com", 390, 92, "middle"),
    ("PRIMARY: health check passing", 540, 242, "middle"),
    ("SECONDARY: used only on failover", 1005, 242, "middle"),
    ("S3 CRR", 779, 292, "middle"),
    ("Global tables", 775, 412, "middle"),
    ("Aurora Global DB", 775, 532, "middle"),
    ("lag < 1 s", 775, 560, "middle"),
    ("forward", 610, 837, "middle"),
    ("matched rule", 1020, 837, "middle"),
    ("notify", 1480, 837, "middle"),
    ("scale up ASG", 1298, 640, "start"),
    ("promote secondary", 958, 640, "start"),
]

# badges: (label, x, y, colour)
BADGES = [
    ("1", 200, 100, GENERIC),
    ("2", 420, 250, GENERIC),
    ("3", 722, 300, GENERIC),
    ("4", 1140, 250, GENERIC),
    ("5", 330, 845, GENERIC),
    ("6", 1290, 730, GENERIC),
    ("7", 1090, 700, GENERIC),
    ("8", 1425, 845, GENERIC),
]

NOTES = [  # text, x, y
    ("Backup plan selects resources tagged", 1515, 352),
    ("Backup=true: Aurora, DynamoDB, S3", 1515, 368),
    ("and the EC2 volumes of the ASG.", 1515, 384),
    ("Warm standby targets", 1515, 440),
    ("RPO: seconds (Aurora lag < 1 s)", 1515, 458),
    ("RTO: about 5 to 10 minutes", 1515, 474),
    ("(DNS 90 s, ASG boot, DB promote)", 1515, 490),
]

TITLE = "Multi-Region Disaster Recovery: Warm Standby with Route 53 Failover"
SUBTITLE = "us-east-1 runs the full stack, eu-west-1 keeps a minimal copy ready: Aurora Global Database, DynamoDB global tables, S3 replication, StackSets, automated failover"

LEGEND_TITLE = "Failover sequence"
KEY_SOLID = "request / data path"
KEY_DASH = "failover and deploy path"
LEGEND = [
    ("1", "Users resolve the app name; Route 53 failover routing answers"),
    ("2", "PRIMARY record is returned while the health check passes (10 s x 3)"),
    ("3", "Data replicates continuously: S3 CRR, DynamoDB tables, Aurora"),
    ("4", "Health check fails: Route 53 returns the SECONDARY record (TTL 60 s)"),
    ("5", "CloudWatch alarm fires; EventBridge forwards it to eu-west-1"),
    ("6", "Lambda runbook scales the standby Auto Scaling group up"),
    ("7", "Lambda promotes the Aurora secondary cluster to a standalone writer"),
    ("8", "SNS notifies the on-call team; failback is a planned manual runbook"),
]
TABLE_TITLE = "DR strategies and timings"
TABLE_ROWS = [
    ("Backup and restore", "RPO hours, RTO 24 h or more, $"),
    ("Pilot light", "RPO minutes, RTO tens of minutes, $$"),
    ("Warm standby (this project)", "RPO seconds, RTO minutes, $$$"),
    ("Multi-site active-active", "RPO near zero, RTO near zero, $$$$"),
    ("Health check", "10 s interval x 3 failures = 30 s"),
    ("DNS TTL", "60 s on the failover records"),
    ("Aurora promote", "about 1 to 2 minutes (unplanned)"),
    ("ASG scale-up", "minutes: boot, then ALB checks"),
]
BULLETS_TITLE = "Warm standby in this project"
BULLETS = [
    "All tiers run at minimum size in eu-west-1",
    "Aurora secondary: read-only replica, lag < 1 s",
    "DynamoDB global tables: both regions take writes",
    "S3 buckets versioned, replication rule + IAM role",
    "StackSets deploy one template to both regions",
    "AWS Backup: tagged resources, copies to eu-west-1",
    "Runbook raises ASG min/desired, then promotes DB",
]
BOX_Y, BOX_H = 910, 250
BOXES = {"legend": (20, 600), "table": (640, 560), "bullets": (1220, 540)}


def esc(t):
    return html.escape(t, quote=True)


def lines_of(sub):
    return sub if isinstance(sub, list) else [sub]


def box(nid):
    cx, cy, _n, sub, *_r, w = NODES[nid]
    h = CARD_H if len(lines_of(sub)) == 1 else 74
    return cx - w / 2, cy - h / 2, w, h


# ----------------------------------------------------------------------------- icon pictograms (40x40, white line art)
def glyph(kind):
    cloud = '<path d="M11 27h18a6 6 0 0 0 .8-11.9A8 8 0 0 0 14.4 14 6.5 6.5 0 0 0 11 27z"/>'
    return {
        "users": '<circle cx="20" cy="13" r="5.5"/><path d="M8 33c0-7 5-11 12-11s12 4 12 11z"/>',
        "r53": '<circle cx="20" cy="20" r="12"/><ellipse cx="20" cy="20" rx="5" ry="12"/><path d="M8 20h24M10 13h20M10 27h20"/>',
        "alb": '<circle cx="20" cy="20" r="3"/><circle cx="9" cy="10" r="3"/><circle cx="9" cy="30" r="3"/><circle cx="31" cy="10" r="3"/><circle cx="31" cy="30" r="3"/><path d="M12 11l5 7M12 29l5-7M28 11l-5 7M28 29l-5-7"/>',
        "ec2": '<rect x="11" y="11" width="18" height="18" rx="2"/><rect x="16" y="16" width="8" height="8"/><path d="M15 6v5M20 6v5M25 6v5M15 29v5M20 29v5M25 29v5M6 15h5M6 20h5M6 25h5M29 15h5M29 20h5M29 25h5"/>',
        "s3": '<path d="M9 13c0-2 5-3.5 11-3.5s11 1.5 11 3.5-5 3.5-11 3.5S9 15 9 13z"/><path d="M9 13l3 19c.3 1.4 4 2.5 8 2.5s7.7-1.1 8-2.5l3-19"/>',
        "ddb": '<ellipse cx="20" cy="11" rx="10" ry="4"/><path d="M10 11v18c0 2.2 4.5 4 10 4s10-1.8 10-4V11M10 20c0 2.2 4.5 4 10 4s10-1.8 10-4"/>',
        "aurora": '<ellipse cx="20" cy="11" rx="10" ry="4"/><path d="M10 11v18c0 2.2 4.5 4 10 4s10-1.8 10-4V11"/><path d="M22 15l-4 7h4l-3 8"/>',
        "stacks": '<path d="M20 8l12 6-12 6-12-6z"/><path d="M8 20l12 6 12-6M8 26l12 6 12-6"/>',
        "cw": '<circle cx="20" cy="21" r="11"/><path d="M20 14v7l5 3M9 8l5-3M31 8l-5-3"/>',
        "eb": '<path d="M20 6l12 7v14l-12 7-12-7V13z"/><circle cx="20" cy="20" r="3.5"/>',
        "lambda": '<path d="M11 8h6l11 24M19 21l-8 11"/>',
        "sns": '<path d="M10 28h20l-3-4v-7a7 7 0 0 0-14 0v7z"/><path d="M17 31a3 3 0 0 0 6 0"/>',
        "backup": '<path d="M20 6l11 4v9c0 7-5 12-11 15C14 31 9 26 9 19v-9z"/><path d="M15 20a5 5 0 0 1 9-3M25 20a5 5 0 0 1-9 3"/>',
    }[kind]


def icon_svg(kind, x, y, size, colour, rounded=True):
    scale = size / 40
    return (
        f'<g transform="translate({x},{y}) scale({scale})">'
        f'<rect width="40" height="40" rx="5" fill="{colour}"/>'
        f'<g fill="none" stroke="#fff" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">{glyph(kind)}</g></g>'
    )


def route53_label(kind):  # draws "53" on the plain Route 53 style icons
    return ""


# ----------------------------------------------------------------------------- SVG
def style_for(kind):
    return {
        "main": ('#232F3E', 2.5, ""),
        "lan": ('#6B7785', 1.8, ""),
        TUN: ('#ED7100', 2.6, ""),
        "alt": ('#8A94A0', 2.0, ' stroke-dasharray="8 5"'),
    }[kind]


def path_d(pts):
    return " ".join(f"{'M' if i == 0 else 'L'}{x},{y}" for i, (x, y) in enumerate(pts))


def svg():
    o = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" font-family="Liberation Sans, Arial, Helvetica, sans-serif">',
        '<defs>',
    ]
    for name, colour in (("a-main", "#232F3E"), ("a-lan", "#6B7785"), ("a-tun", "#ED7100"), ("a-alt", "#8A94A0")):
        o.append(f'<marker id="{name}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{colour}"/></marker>')
    o += ['</defs>', f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
          f'<text x="20" y="34" font-size="22" font-weight="bold" fill="#232F3E">{esc(TITLE)}</text>',
          f'<text x="20" y="56" font-size="13" fill="#687078">{esc(SUBTITLE)}</text>']

    for gid, label, x, y, w, h, kind, *opt in GROUPS:
        dx = opt[0] if opt else 10
        if kind == "cloud":
            o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="none" stroke="#232F3E" stroke-width="2"/>')
            o.append(f'<text x="{x + 12}" y="{y + 22}" font-size="15" font-weight="bold" fill="#232F3E">{esc(label)}</text>')
        elif kind == "onprem":
            o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="#F7F9FA" stroke="#5A6C86" stroke-width="2" stroke-dasharray="9 5"/>')
            o.append(icon_svg("dc", x + 8, y + 6, 26, "#5A6C86"))
            o.append(f'<text x="{x + 42}" y="{y + 24}" font-size="14" font-weight="bold" fill="#232F3E">{esc(label)}</text>')
        elif kind == "vpc":
            o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="#ffffff" stroke="{NET}" stroke-width="2"/>')
            o.append(icon_svg("vpc", x + 8, y + 5, 24, NET))
            o.append(f'<text x="{x + 40}" y="{y + 22}" font-size="13.5" font-weight="bold" fill="#232F3E">{esc(label)}</text>')
        elif kind == "subnet":
            o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="#E9F3FA" stroke="#147EBA" stroke-width="1.3"/>')
            o.append(f'<text x="{x + dx}" y="{y + 17}" font-size="11.5" fill="#147EBA">{esc(label)}</text>')
        elif kind == "asg":
            o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="#FFF8F1" stroke="#ED7100" stroke-width="1.5" stroke-dasharray="7 4"/>')
            o.append(icon_svg("asg", x + dx - 28, y + h - 28, 20, COMPUTE))
            o.append(f'<text x="{x + dx}" y="{y + h - 12}" font-size="12" font-weight="bold" fill="#B85A00">{esc(label)}</text>')
        else:
            o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" fill="#F7F9FA" stroke="#8C98A4" stroke-width="1.3" stroke-dasharray="7 5"/>')
            o.append(f'<text x="{x + 12}" y="{y + 22}" font-size="13" font-weight="bold" fill="#545B64">{esc(label)}</text>')

    for e in EDGES:
        colour, width, dash = style_for(e["kind"])
        marker = {"main": "a-main", "lan": "a-lan", TUN: "a-tun", "alt": "a-alt"}[e["kind"]]
        ends = ""
        if e["arrow"] in ("end", "both"):
            ends += f' marker-end="url(#{marker})"'
        if e["arrow"] == "both":
            ends += f' marker-start="url(#{marker})"'
        o.append(f'<path d="{path_d(e["pts"])}" fill="none" stroke="{colour}" stroke-width="{width}"{dash}{ends} stroke-linejoin="round"/>')

    for text, x, y in AZ_LABELS:
        o.append(f'<text x="{x}" y="{y}" font-size="12" font-weight="bold" fill="#545B64" text-anchor="middle">{esc(text)}</text>')

    for text, x, y, a in EDGE_TEXTS:
        w = len(text) * 5.7 + 8
        left = {"middle": x - w / 2, "start": x - 3, "end": x - w + 3}[a]
        o.append(f'<rect x="{left}" y="{y - 12}" width="{w}" height="16" fill="#ffffff" fill-opacity="0.92"/>')
        o.append(f'<text x="{x}" y="{y}" font-size="11" fill="#545B64" text-anchor="{a}">{esc(text)}</text>')
    for text, x, y in NOTES:
        o.append(f'<text x="{x}" y="{y}" font-size="11" font-style="italic" fill="#687078">{esc(text)}</text>')

    for nid, (cx, cy, name, sub, colour, ic, _d, w) in NODES.items():
        x, y, _w, h = box(nid)
        o.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="7" fill="#ffffff" stroke="#9AA5B1" stroke-width="1.5"/>')
        o.append(icon_svg(ic, x + 8, cy - 17, 34, colour))
        subs = lines_of(sub)
        top = cy - (3 if len(subs) == 1 else 15)
        o.append(f'<text x="{x + 49}" y="{top}" font-size="12.5" font-weight="bold" fill="#232F3E">{esc(name)}</text>')
        for i, s in enumerate(subs):
            o.append(f'<text x="{x + 49}" y="{top + 16 + i * 13}" font-size="10.5" fill="#687078">{esc(s)}</text>')

    for label, bx, by, colour in BADGES:
        o.append(f'<circle cx="{bx}" cy="{by}" r="11" fill="{colour}" stroke="#ffffff" stroke-width="2"/>')
        o.append(f'<text x="{bx}" y="{by + 4}" font-size="11" font-weight="bold" fill="#ffffff" text-anchor="middle">{label}</text>')

    # bottom boxes
    lx, lw = BOXES["legend"]
    o.append(f'<rect x="{lx}" y="{BOX_Y}" width="{lw}" height="{BOX_H}" rx="8" fill="#ffffff" stroke="#9AA5B1"/>')
    o.append(f'<text x="{lx + 12}" y="{BOX_Y + 22}" font-size="13" font-weight="bold" fill="#232F3E">{esc(LEGEND_TITLE)}</text>')
    for i, (badge, line) in enumerate(LEGEND, 1):
        y = BOX_Y + 24 + i * 21
        o.append(f'<circle cx="{lx + 20}" cy="{y - 4}" r="8.5" fill="{GENERIC}"/>')
        o.append(f'<text x="{lx + 20}" y="{y}" font-size="9.5" font-weight="bold" fill="#ffffff" text-anchor="middle">{badge}</text>')
        o.append(f'<text x="{lx + 38}" y="{y}" font-size="11.5" fill="#232F3E">{esc(line)}</text>')
    yk = BOX_Y + BOX_H - 14
    o.append(f'<line x1="{lx + 12}" y1="{yk - 4}" x2="{lx + 44}" y2="{yk - 4}" stroke="#232F3E" stroke-width="2.5"/>')
    o.append(f'<text x="{lx + 52}" y="{yk}" font-size="11" fill="#545B64">{esc(KEY_SOLID)}</text>')
    o.append(f'<line x1="{lx + 150}" y1="{yk - 4}" x2="{lx + 182}" y2="{yk - 4}" stroke="#8A94A0" stroke-width="2" stroke-dasharray="8 5"/>')
    o.append(f'<text x="{lx + 190}" y="{yk}" font-size="11" fill="#545B64">{esc(KEY_DASH)}</text>')

    tx, tw = BOXES["table"]
    o.append(f'<rect x="{tx}" y="{BOX_Y}" width="{tw}" height="{BOX_H}" rx="8" fill="#ffffff" stroke="#9AA5B1"/>')
    o.append(f'<text x="{tx + 12}" y="{BOX_Y + 22}" font-size="13" font-weight="bold" fill="#232F3E">{esc(TABLE_TITLE)}</text>')
    for i, (a_, b_) in enumerate(TABLE_ROWS, 1):
        y = BOX_Y + 24 + i * 25
        if i % 2 == 0:
            o.append(f'<rect x="{tx + 8}" y="{y - 16}" width="{tw - 16}" height="22" fill="#F3F5F7"/>')
        o.append(f'<text x="{tx + 16}" y="{y}" font-size="12" fill="#545B64">{esc(a_)}</text>')
        o.append(f'<text x="{tx + 200}" y="{y}" font-size="12" font-weight="bold" fill="#232F3E">{esc(b_)}</text>')

    bx, bw = BOXES["bullets"]
    o.append(f'<rect x="{bx}" y="{BOX_Y}" width="{bw}" height="{BOX_H}" rx="8" fill="#ffffff" stroke="#9AA5B1"/>')
    o.append(f'<text x="{bx + 12}" y="{BOX_Y + 22}" font-size="13" font-weight="bold" fill="#232F3E">{esc(BULLETS_TITLE)}</text>')
    for i, item in enumerate(BULLETS):
        o.append(f'<circle cx="{bx + 20}" cy="{BOX_Y + 48 + i * 27}" r="2.6" fill="{COMPUTE}"/>')
        o.append(f'<text x="{bx + 32}" y="{BOX_Y + 52 + i * 27}" font-size="12" fill="#232F3E">{esc(item)}</text>')
    o.append("</svg>")
    return "\n".join(o)


# ----------------------------------------------------------------------------- draw.io
def drawio():
    c = []
    geo = lambda x, y, w, h: f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/>'
    base = "points=[[0,0],[0.25,0],[0.5,0],[0.75,0],[1,0],[1,0.25],[1,0.5],[1,0.75],[1,1],[0.75,1],[0.5,1],[0.25,1],[0,1],[0,0.75],[0,0.5],[0,0.25]];outlineConnect=0;gradientColor=none;html=1;whiteSpace=wrap;fontSize=12;fontStyle=0;container=0;pointerEvents=0;collapsible=0;recursiveResize=0;shape=mxgraph.aws4.group;verticalAlign=top;align=left;spacingLeft=30;"
    styles = {
        "cloud": base + "grIcon=mxgraph.aws4.group_aws_cloud_alt;strokeColor=#232F3E;fillColor=none;fontColor=#232F3E;fontStyle=1;fontSize=14;",
        "onprem": base + "grIcon=mxgraph.aws4.group_corporate_data_center;strokeColor=#5A6C86;fillColor=#F7F9FA;fontColor=#232F3E;dashed=1;fontStyle=1;fontSize=13;",
        "vpc": base + "grIcon=mxgraph.aws4.group_vpc2;strokeColor=#8C4FFF;fillColor=none;fontColor=#232F3E;fontStyle=1;",
        "subnet": base + "grIcon=mxgraph.aws4.group_security_group;grStroke=0;strokeColor=#147EBA;fillColor=#E9F3FA;fontColor=#147EBA;fontSize=11;spacingLeft=10;",
        "asg": base.replace("verticalAlign=top", "verticalAlign=bottom") + "grIcon=mxgraph.aws4.group_auto_scaling_group;strokeColor=#ED7100;fillColor=#FFF8F1;dashed=1;fontColor=#B85A00;fontStyle=1;",
        "zone": "rounded=1;arcSize=2;whiteSpace=wrap;html=1;fillColor=#F7F9FA;strokeColor=#8C98A4;dashed=1;dashPattern=7 5;verticalAlign=top;align=left;spacingLeft=12;spacingTop=2;fontStyle=1;fontSize=13;fontColor=#545B64;",
    }
    for gid, label, x, y, w, h, kind, *opt in GROUPS:
        c.append(f'<mxCell id="{gid}" value="{esc(label)}" style="{styles[kind]}" vertex="1" parent="1">{geo(x, y, w, h)}</mxCell>')
    for i, (text, x, y) in enumerate(AZ_LABELS, 1):
        c.append(f'<mxCell id="az{i}" value="{esc(text)}" style="text;html=1;align=center;verticalAlign=middle;fontSize=12;fontStyle=1;fontColor=#545B64;" vertex="1" parent="1">{geo(x - 90, y - 14, 180, 18)}</mxCell>')
    for nid, (cx, cy, name, sub, colour, _g, icon, w) in NODES.items():
        x, y, _w, h = box(nid)
        subs = "&lt;br&gt;".join(esc(s) for s in lines_of(sub))
        v = f'&lt;b&gt;{esc(name)}&lt;/b&gt;&lt;br&gt;&lt;font style=&quot;font-size:10px&quot; color=&quot;#687078&quot;&gt;{subs}&lt;/font&gt;'
        c.append(f'<mxCell id="{nid}" value="{v}" style="rounded=1;arcSize=12;whiteSpace=wrap;html=1;align=left;verticalAlign=middle;spacingLeft=46;fillColor=#FFFFFF;strokeColor=#9AA5B1;strokeWidth=1.5;fontSize=12;fontColor=#232F3E;" vertex="1" parent="1">{geo(x, y, w, h)}</mxCell>')
        c.append(f'<mxCell id="{nid}_icon" value="" style="sketch=0;outlineConnect=0;fontColor=#232F3E;fillColor={colour};strokeColor=#ffffff;dashed=0;html=1;aspect=fixed;shape=mxgraph.aws4.resourceIcon;resIcon={icon};" vertex="1" parent="{nid}">{geo(8, h / 2 - 17, 34, 34)}</mxCell>')
    sides = {"l": (0, .5), "r": (1, .5), "t": (.5, 0), "b": (.5, 1)}
    looks = {
        "main": "strokeColor=#232F3E;strokeWidth=2.5;",
        "lan": "strokeColor=#6B7785;strokeWidth=1.8;",
        TUN: "strokeColor=#ED7100;strokeWidth=2.6;",
        "alt": "strokeColor=#8A94A0;strokeWidth=2;dashed=1;dashPattern=8 5;",
    }
    for i, e in enumerate(EDGES, 1):
        arrows = {"end": "endArrow=block;endFill=1;startArrow=none;", "both": "endArrow=block;endFill=1;startArrow=block;startFill=1;", "none": "endArrow=none;startArrow=none;"}[e["arrow"]]
        pts = e["pts"]
        attrs = ""
        extra = ""
        if e.get("src"):
            attrs += f' source="{e["src"][0]}"'
            ex, ey = sides[e["src"][1]]
            extra += f"exitX={ex};exitY={ey};exitDx=0;exitDy=0;"
        if e.get("dst"):
            attrs += f' target="{e["dst"][0]}"'
            nx, ny = sides[e["dst"][1]]
            extra += f"entryX={nx};entryY={ny};entryDx=0;entryDy=0;"
        waypoints = "".join(f'<mxPoint x="{x}" y="{y}"/>' for x, y in pts[1:-1])
        geom = (f'<mxGeometry relative="1" as="geometry"><mxPoint x="{pts[0][0]}" y="{pts[0][1]}" as="sourcePoint"/>'
                f'<mxPoint x="{pts[-1][0]}" y="{pts[-1][1]}" as="targetPoint"/>'
                + (f'<Array as="points">{waypoints}</Array>' if waypoints else "") + '</mxGeometry>')
        c.append(f'<mxCell id="edge{i}" value="" style="html=1;rounded=0;{arrows}{looks[e["kind"]]}{extra}" edge="1" parent="1"{attrs}>{geom}</mxCell>')
    for i, (text, x, y, a) in enumerate(EDGE_TEXTS, 1):
        w = int(len(text) * 6 + 10)
        left = {"middle": x - w / 2, "start": x - 3, "end": x - w + 3}[a]
        c.append(f'<mxCell id="label{i}" value="{esc(text)}" style="text;html=1;align=center;verticalAlign=middle;fontSize=11;fontColor=#545B64;" vertex="1" parent="1">{geo(left, y - 14, w, 18)}</mxCell>')
    for i, (text, x, y) in enumerate(NOTES, 1):
        c.append(f'<mxCell id="note{i}" value="{esc(text)}" style="text;html=1;align=left;verticalAlign=middle;fontSize=11;fontStyle=2;fontColor=#687078;" vertex="1" parent="1">{geo(x - 3, y - 14, 560, 18)}</mxCell>')
    for i, (label, bx, by, colour) in enumerate(BADGES, 1):
        c.append(f'<mxCell id="badge{i}" value="{label}" style="ellipse;whiteSpace=wrap;html=1;aspect=fixed;fillColor={colour};strokeColor=#ffffff;strokeWidth=2;fontColor=#ffffff;fontStyle=1;fontSize=11;" vertex="1" parent="1">{geo(bx - 11, by - 11, 22, 22)}</mxCell>')

    panel = "rounded=1;arcSize=3;whiteSpace=wrap;html=1;align=left;verticalAlign=top;spacingLeft=12;spacingTop=6;fillColor=#FFFFFF;strokeColor=#9AA5B1;fontSize=11;fontColor=#232F3E;"
    lx, lw = BOXES["legend"]
    legend = f"&lt;b&gt;{esc(LEGEND_TITLE)}&lt;/b&gt;&lt;br&gt;&lt;br&gt;" + "&lt;br&gt;".join(f"{b}. " + esc(t) for b, t in LEGEND)
    legend += f"&lt;br&gt;&lt;br&gt;&lt;i&gt;Solid: {esc(KEY_SOLID)}. Dashed: {esc(KEY_DASH)}.&lt;/i&gt;"
    c.append(f'<mxCell id="legend" value="{legend}" style="{panel}" vertex="1" parent="1">{geo(lx, BOX_Y, lw, BOX_H)}</mxCell>')
    tx, tw = BOXES["table"]
    table = f"&lt;b&gt;{esc(TABLE_TITLE)}&lt;/b&gt;&lt;br&gt;&lt;br&gt;" + "&lt;br&gt;".join(f"{esc(a)}: &lt;b&gt;{esc(b)}&lt;/b&gt;" for a, b in TABLE_ROWS)
    c.append(f'<mxCell id="security" value="{table}" style="{panel}" vertex="1" parent="1">{geo(tx, BOX_Y, tw, BOX_H)}</mxCell>')
    bx, bw = BOXES["bullets"]
    bullets = f"&lt;b&gt;{esc(BULLETS_TITLE)}&lt;/b&gt;&lt;br&gt;&lt;br&gt;" + "&lt;br&gt;".join("- " + esc(i) for i in BULLETS)
    c.append(f'<mxCell id="scale" value="{bullets}" style="{panel}" vertex="1" parent="1">{geo(bx, BOX_Y, bw, BOX_H)}</mxCell>')
    title = f'&lt;b&gt;&lt;font style=&quot;font-size:22px&quot;&gt;{esc(TITLE)}&lt;/font&gt;&lt;/b&gt;&lt;br&gt;&lt;font color=&quot;#687078&quot; style=&quot;font-size:13px&quot;&gt;{esc(SUBTITLE)}&lt;/font&gt;'
    c.append(f'<mxCell id="title" value="{title}" style="text;html=1;align=left;verticalAlign=top;" vertex="1" parent="1">' + geo(20, 12, 1300, 52) + '</mxCell>')
    body = "\n        ".join(c)
    return ('<mxfile host="app.diagrams.net" agent="generate_diagram.py" version="24.0.0">\n  <diagram id="architecture" name="Architecture">\n'
            f'    <mxGraphModel dx="{W}" dy="{H}" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" pageWidth="{W}" pageHeight="{H}" math="0" shadow="0">\n'
            f'      <root>\n        <mxCell id="0"/>\n        <mxCell id="1" parent="0"/>\n        {body}\n      </root>\n    </mxGraphModel>\n  </diagram>\n</mxfile>\n')


def main():
    open(os.path.join(OUT, "architecture.svg"), "w", encoding="utf-8").write(svg())
    open(os.path.join(OUT, "architecture.drawio"), "w", encoding="utf-8").write(drawio())
    conv = shutil.which("rsvg-convert")
    if conv:
        subprocess.run([conv, "-z", "2", "-o", os.path.join(OUT, "architecture.png"), os.path.join(OUT, "architecture.svg")], check=True)
    print("done")


if __name__ == "__main__":
    main()
