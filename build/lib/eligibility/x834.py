"""Write validated enrollments as an ANSI X12 834 (5010) benefit enrollment file.

This is a simplified full-file ("audit", maintenance type 030) writer covering
the loops carriers check first: INS, REF, NM1, DMG, HD and DTP. It is for
demonstration and testing; a production feed would follow each carrier's
companion guide and pass an EDI validator before transmission.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from .config import Config
from .models import Enrollment

REL = {"EE": "18", "SP": "01", "CH": "19"}
TIER = {"EE": "EMP", "ES": "ESP", "EC": "ECH", "FAM": "FAM"}
LINE = {"medical": "HLT", "dental": "DEN", "vision": "VIS"}


def _d8(d) -> str:
    return d.strftime("%Y%m%d")


def build_834(rows: list[Enrollment], cfg: Config, sponsor: str, carrier: str,
              control: int = 1, now: datetime | None = None) -> str:
    now = now or datetime.now()
    ctl = f"{control:09d}"
    seg: list[str] = []
    isa = ["ISA", "00", " " * 10, "00", " " * 10, "ZZ", sponsor[:15].ljust(15), "ZZ",
           carrier[:15].ljust(15), now.strftime("%y%m%d"), now.strftime("%H%M"), "^", "00501",
           ctl, "0", "T", ":"]
    seg.append("*".join(isa))
    seg.append(f"GS*BE*{sponsor}*{carrier}*{now:%Y%m%d}*{now:%H%M}*{control}*X*005010X220A1")
    body_start = len(seg)
    seg.append("ST*834*0001*005010X220A1")
    seg.append(f"BGN*00*{ctl}*{now:%Y%m%d}*{now:%H%M}****4")
    seg.append(f"N1*P5*{sponsor}*FI*000000000")
    seg.append(f"N1*IN*{carrier}*FI*000000000")

    # one INS loop per person, holding one HD loop per plan they are on
    people: dict[str, list[Enrollment]] = defaultdict(list)
    for e in rows:
        people[e.member_id].append(e)
    ordered = sorted(people.items(), key=lambda kv: (kv[1][0].subscriber_id, kv[1][0].relationship != "EE", kv[0]))
    for mid, lines in ordered:
        p = lines[0]
        sub = "Y" if p.relationship == "EE" else "N"
        seg.append(f"INS*{sub}*{REL.get(p.relationship, '19')}*030*XN*A***FT")
        seg.append(f"REF*0F*{p.subscriber_id}")
        seg.append(f"REF*17*{mid}")
        seg.append(f"NM1*IL*1*{p.last_name}*{p.first_name}****34*{p.ssn}")
        if p.zip_code:
            seg.append(f"N4***{p.zip_code}")
        seg.append(f"DMG*D8*{_d8(p.dob)}*{p.gender or 'U'}")
        for e in lines:
            plan = cfg.plans[e.plan_code]
            seg.append(f"HD*030**{LINE.get(plan.line, 'HLT')}*{plan.carrier_plan_id}*{TIER[e.tier]}")
            seg.append(f"DTP*348*D8*{_d8(e.effective_date)}")
            if e.termination_date:
                seg.append(f"DTP*349*D8*{_d8(e.termination_date)}")

    st_count = len(seg) - body_start + 1  # include SE itself
    seg.append(f"SE*{st_count}*0001")
    seg.append(f"GE*1*{control}")
    seg.append(f"IEA*1*{ctl}")
    return "~\n".join(seg) + "~\n"
