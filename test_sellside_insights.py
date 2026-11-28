# -*- coding: utf-8 -*-
import datetime as dt
import os

import sellside_insights as S


def test_placeholder():
    assert S.parse_date("Wed, 25 Nov 2026 00:00:00 +0100") == "2026-11-25"
