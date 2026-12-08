from datetime import datetime

from eligibility.x834 import build_834


def test_834_envelope_is_well_formed(make, cfg):
    rows = [make(tier="ES"), make(member_id="E1-01", relationship="SP", first_name="Bo",
                                  ssn="912340004", tier="ES")]
    text = build_834(rows, cfg, "SPONSOR", "CARRIER", control=42,
                     now=datetime(2026, 12, 1, 9, 30))
    segs = [s.strip() for s in text.split("~") if s.strip()]
    assert len(segs[0]) == 105  # ISA is fixed width (106 with terminator)
    st, se = segs.index(next(s for s in segs if s.startswith("ST*"))), \
        segs.index(next(s for s in segs if s.startswith("SE*")))
    assert int(segs[se].split("*")[1]) == se - st + 1
    ins = [s for s in segs if s.startswith("INS*")]
    assert ins[0].startswith("INS*Y*18") and ins[1].startswith("INS*N*01")
    assert "HD*030**HLT*ACME-PPO-500*ESP" in segs
    assert segs[-1] == "IEA*1*000000042"
