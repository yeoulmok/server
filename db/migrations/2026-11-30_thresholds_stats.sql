-- 계곡별 수위 기준 (water_stats 125곳 11/25 밤 → 11/30 반영)
-- 비 없을 때(6시간 무강수) 30분 상승 99.9% = 평소 출렁임. 0.10m 기준이면 비 없이도 울리는 곳만 올림.
-- 재현(backtest) 적중 사건은 모두 비 규칙이나 붙잡기 규칙이 수위 최고 전에 울려서, 올려도 놓침은 안 늘어남.
--   영영포리 전천 : 섬강유원지와 같은 수위계(전천교 1006660) → 같은 0.25 / 0.50 / 0.75
--   사정동 유등천 : 평소 0.06m, 비 없이 0.10m 5번 → 0.15 / 0.30 / 0.45
--   서면 후천     : 평소 0.06m, 비 없이 0.10m 4번 → 0.15 / 0.30 / 0.45
--   복수면 유등천 : 평소 0.08m, 비 없이 0.10m 8번 → 0.20 / 0.40 / 0.60
-- 안 바꾼 곳 : 용석리 주천강(평소 0.06m지만 비 없이 0.10m 0번 → 올려도 얻는 게 없음),
--             내리자는 제안(유천리 송천, 내촌천 2곳) — 큰비 1~5번뿐이라 근거 약함
UPDATE valley_thresholds t
SET water_rise_m = v.m
FROM (VALUES
  ('영영포리 전천', 'caution', 0.25), ('영영포리 전천', 'danger', 0.50), ('영영포리 전천', 'evacuate', 0.75),
  ('사정동 유등천', 'caution', 0.15), ('사정동 유등천', 'danger', 0.30), ('사정동 유등천', 'evacuate', 0.45),
  ('서면 후천',     'caution', 0.15), ('서면 후천',     'danger', 0.30), ('서면 후천',     'evacuate', 0.45),
  ('복수면 유등천', 'caution', 0.20), ('복수면 유등천', 'danger', 0.40), ('복수면 유등천', 'evacuate', 0.60)
) AS v(name, level, m), valleys va
WHERE t.valley_id = va.id AND va.name = v.name AND t.level = v.level;
SELECT va.name, t.level, t.water_rise_m FROM valley_thresholds t JOIN valleys va ON va.id = t.valley_id
WHERE va.name IN ('영영포리 전천', '사정동 유등천', '서면 후천', '복수면 유등천') ORDER BY va.name, t.water_rise_m;
