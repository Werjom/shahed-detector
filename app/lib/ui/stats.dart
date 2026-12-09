// Вкладка «Статистика»: итоги за период, графики по одному показателю на график, здоровье системы.
import 'package:fl_chart/fl_chart.dart';
import 'package:flutter/material.dart';

import '../core.dart';
import 'common.dart';

class StatsPage extends StatefulWidget {
  const StatsPage({super.key});

  @override
  State<StatsPage> createState() => _StatsPageState();
}

// что показываем: ключ, название, единица, тип
const _charts = [
  ('ev.total', 'События', 'шт', 'bar', accent),
  ('ev.cls.shahed', 'События «похоже на шахед»', 'шт', 'bar', Color(0xFFF25555)),
  ('ev.cls.ppo', 'События «ППО / взрыв»', 'шт', 'bar', Color(0xFFF5A524)),
  ('alert', 'Официальная тревога', '% времени', 'bar', Color(0xFFF25555)),
  ('ov.level', 'Громкость на балконе', 'дБ', 'line', accent),
  ('online_s', 'Звук шёл', '%', 'line', Color(0xFF3ECF8E)),
];

class _StatsPageState extends State<StatsPage> {
  int hours = 24;
  Map? series, summary;
  List health = [];
  String? err;
  final Set<String> hidden = {};

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final now = DateTime.now().millisecondsSinceEpoch / 1000;
      final from = now - hours * 3600;
      final keys = _charts.map((c) => c.$1).join(',');
      final bins = hours <= 6 ? 36 : hours <= 24 ? 24 : 28;
      final s = await Api.get('/api/stats/series?keys=$keys&from=$from&to=$now&bins=$bins') as Map;
      final sum = await Api.get('/api/stats/summary?from=$from&to=$now') as Map;
      final h = await Api.get('/api/health') as List;
      if (mounted) {
        setState(() {
          series = s;
          summary = sum;
          health = h;
          err = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => err = '$e');
    }
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(12, 10, 12, 30), children: [
          SegmentedButton<int>(
            segments: const [
              ButtonSegment(value: 6, label: Text('6 ч')),
              ButtonSegment(value: 24, label: Text('сутки')),
              ButtonSegment(value: 168, label: Text('неделя')),
            ],
            selected: {hours},
            onSelectionChanged: (s) {
              setState(() => hours = s.first);
              _load();
            },
          ),
          if (err != null) Padding(padding: const EdgeInsets.all(12), child: Text(err!)),
          if (summary != null) _tiles(summary!),
          if (series != null) ...[
            for (final c in _charts)
              if (!hidden.contains(c.$1)) _chart(c),
            Wrap(spacing: 6, children: [
              for (final c in _charts)
                FilterChip(
                  label: Text(c.$2, style: const TextStyle(fontSize: 12)),
                  selected: !hidden.contains(c.$1),
                  onSelected: (v) => setState(() => v ? hidden.remove(c.$1) : hidden.add(c.$1)),
                ),
            ]),
          ],
          if (health.isNotEmpty) _health(),
        ]),
      );

  Widget _tiles(Map s) {
    Widget t(String v, String k) => Expanded(
          child: Column(children: [
            Text(v, style: const TextStyle(fontSize: 20, fontWeight: FontWeight.w800)),
            Text(k, style: const TextStyle(fontSize: 11, color: Colors.white54), textAlign: TextAlign.center),
          ]),
        );
    final cls = (s['events_by_class'] as Map? ?? {});
    return Section(
      title: 'Итоги',
      child: Column(children: [
        Row(children: [t('${s['events']}', 'событий'), t('${s['events_labeled']}', 'размечено'), t('${s['alerts']}', 'тревог'), t('${s['alert_hours']} ч', 'под тревогой')]),
        const SizedBox(height: 12),
        Row(children: [
          t('${s['online_pct'] ?? '—'}%', 'звук шёл'),
          t('${s['level_night'] ?? '—'}', 'фон ночью, дБ'),
          t('${s['level_day'] ?? '—'}', 'фон днём, дБ'),
          t('${(s['drops'] as num) + (s['net_drop'] as num)}', 'потери кадров'),
        ]),
        if (cls.isNotEmpty) ...[
          const SizedBox(height: 12),
          Wrap(spacing: 6, runSpacing: 6, children: [for (final e in cls.entries) ClassChip(e.key as String, text: '${clsName(e.key as String)} ${e.value}', dense: true)]),
        ],
      ]),
    );
  }

  Widget _chart((String, String, String, String, Color) c) {
    final t = (series!['t'] as List).cast<num>();
    final v = ((series!['series'] as Map)[c.$1] as List?) ?? [];
    final pts = <(double, double)>[
      for (var i = 0; i < t.length && i < v.length; i++)
        if (v[i] != null) (t[i].toDouble(), (v[i] as num).toDouble())
    ];
    final total = pts.fold<double>(0, (a, p) => a + p.$2);
    final head = c.$4 == 'bar' && c.$3 == 'шт' ? 'всего ${total.round()}' : pts.isEmpty ? '' : 'сейчас ${pts.last.$2.toStringAsFixed(1)} ${c.$3}';
    Widget body;
    if (pts.isEmpty) {
      body = const SizedBox(height: 60, child: Center(child: Text('нет данных за период', style: TextStyle(color: Colors.white38))));
    } else if (c.$4 == 'line') {
      body = LineSpark(spots: [for (final p in pts) FlSpot(p.$1, p.$2)], color: c.$5, height: 120, yLabel: (y) => y.round().toString());
    } else {
      final maxY = pts.map((p) => p.$2).fold<double>(1, (a, b) => b > a ? b : a);
      body = SizedBox(
        height: 120,
        child: BarChart(BarChartData(
          maxY: c.$3.startsWith('%') ? 100 : maxY * 1.15,
          gridData: FlGridData(drawVerticalLine: false, getDrawingHorizontalLine: (_) => const FlLine(color: Colors.white10, strokeWidth: 1)),
          borderData: FlBorderData(show: false),
          barTouchData: BarTouchData(
            touchTooltipData: BarTouchTooltipData(
              getTooltipColor: (_) => Colors.black87,
              getTooltipItem: (g, _, rod, _) => BarTooltipItem('${dhm(pts[g.x].$1)}\n${rod.toY.toStringAsFixed(rod.toY < 10 ? 1 : 0)} ${c.$3}',
                  const TextStyle(color: Colors.white, fontSize: 12)),
            ),
          ),
          titlesData: FlTitlesData(
            topTitles: const AxisTitles(sideTitles: SideTitles(showTitles: false)),
            rightTitles: const AxisTitles(sideTitles: SideTitles(showTitles: false)),
            leftTitles: AxisTitles(
                sideTitles: SideTitles(
                    showTitles: true,
                    reservedSize: 30,
                    getTitlesWidget: (y, m) => Text(y.round().toString(), style: const TextStyle(fontSize: 10, color: Colors.white54)))),
            bottomTitles: AxisTitles(
                sideTitles: SideTitles(
                    showTitles: true,
                    reservedSize: 18,
                    getTitlesWidget: (x, m) {
                      final i = x.toInt();
                      if (i % ((pts.length / 4).ceil().clamp(1, 99)) != 0 || i >= pts.length) return const SizedBox();
                      return Text(hours > 24 ? dhm(pts[i].$1).substring(0, 5) : hm(pts[i].$1), style: const TextStyle(fontSize: 10, color: Colors.white54));
                    })),
          ),
          barGroups: [
            for (var i = 0; i < pts.length; i++)
              BarChartGroupData(x: i, barRods: [
                BarChartRodData(
                    toY: pts[i].$2,
                    color: c.$5,
                    width: (240 / pts.length).clamp(3, 14),
                    borderRadius: const BorderRadius.vertical(top: Radius.circular(4)))
              ]),
          ],
        )),
      );
    }
    return Section(
      title: c.$2,
      trailing: Text(head, style: const TextStyle(fontSize: 12, color: Colors.white70)),
      child: body,
    );
  }

  Widget _health() {
    const icon = {'ok': '✅', 'warn': '⚠️', 'fail': '❌'};
    return Section(
      title: 'Здоровье системы',
      child: Column(children: [
        for (final h in health.cast<Map>())
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 4),
            child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(icon[h['status']] ?? '•'),
              const SizedBox(width: 8),
              Expanded(
                child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Text(h['name'] as String, style: const TextStyle(fontWeight: FontWeight.w600)),
                  Text(h['detail'] as String, style: const TextStyle(fontSize: 12, color: Colors.white54)),
                ]),
              ),
            ]),
          ),
      ]),
    );
  }
}
