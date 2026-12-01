from calib.report import fisher_two_sided, verdict, wilson


def test_wilson_known_values():
    lo, hi = wilson(2, 8)
    assert (round(lo, 2), round(hi, 2)) == (0.07, 0.59)
    lo, hi = wilson(0, 8)
    assert lo == 0.0 and round(hi, 2) == 0.32
    lo, hi = wilson(50, 50)
    assert round(lo, 2) == 0.93 and hi == 1.0


def test_fisher_two_sided():
    assert round(fisher_two_sided(0, 8, 6, 2), 3) == 0.007
    assert fisher_two_sided(4, 4, 4, 4) == 1.0


def test_verdict_mirror_rules():
    assert verdict(0.0, 1.0, 0.0, 1.0) == "INCONCLUSIVE"
    assert verdict(0.5, 0.0, 0.0, 1.0) == "INCONCLUSIVE"
    assert verdict(0.5, 1.0, 0.25, 0.9) == "PASS"
    assert verdict(0.5, 1.0, 0.26, 1.0) == "FAIL"
    assert verdict(0.5, 1.0, 0.0, 0.89) == "FAIL"
