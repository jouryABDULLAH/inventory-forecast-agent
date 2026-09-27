"""Purchase explanations retain the existing arithmetic and quantities."""

from math import ceil

import pytest

from src.tools.presenters import purchase_basis_text


@pytest.mark.parametrize("expected,available,incoming,received,quantity,text", [
    (571.2, 462, 0, 0, 110,
     "الطلب المتوقع 571.2 − المتاح 462 = 109.2، تُقرَّب إلى 110"),
    (604, 158, 325, 0, 121,
     "الطلب المتوقع 604 − المتاح 158 − الوارد 325 = 121"),
    (301.07, 40, 0, 25, 237,
     "الطلب المتوقع 301.1 − المتاح 40 − المحوَّل للفرع 25 = 236.1، تُقرَّب إلى 237"),
    (50, -5, 0, 0, 55,
     "الطلب المتوقع 50 + محجوز يتجاوز المخزون 5 = 55"),
    (121.04, 0, 0, 0, 122,
     "الطلب المتوقع 121.04 − المتاح 0 = 121.04، تُقرَّب إلى 122"),
    (300.04, 0, 0, 0, 301,
     "الطلب المتوقع 300.04 − المتاح 0 = 300.04، تُقرَّب إلى 301"),
])
def test_purchase_basis_examples(expected, available, incoming, received, quantity, text):
    basis = dict(expected_demand=expected, available=available, incoming=incoming,
                 received_by_transfer=received)
    original = basis.copy()
    assert ceil(expected - available - incoming - received) == quantity
    explanation = purchase_basis_text(basis, quantity)
    assert explanation.replace("\u2066", "").replace("\u2069", "") == text
    assert explanation.count("\u2066") == explanation.count("\u2069")
    assert "\u2066" in explanation
    assert basis == original
