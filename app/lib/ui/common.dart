// Общие элементы интерфейса: цвета классов, карточки, форматирование, мини-графики.
import 'package:fl_chart/fl_chart.dart';
import 'package:flutter/material.dart';

import '../core.dart';

// Классы приходят с сервера (/api/classes): встроенные + свои. Ниже — значения по умолчанию до загрузки.
final Map<String, Color> classColors = {
  'shahed': Color(0xFFF25555),
  'rocket': Color(0xFFC77DFF),
  'ppo': Color(0xFFF5A524),
  'moto': Color(0xFF4EA8FE),
  'car': Color(0xFF2EC4B6),
  'other': Color(0xFF9AA3B5),
  'ignore': Color(0xFF3ECF8E),
};
final Map<String, String> classKinds = {'shahed': 'threat', 'rocket': 'threat', 'ppo': 'threat', 'ignore': 'ignore'};
final Map<String, bool> classTransient = {'rocket': true, 'ppo': true};
final Map<String, bool> classBuiltin = {};
final Map<String, String> classNames = {
  'shahed': 'Шахед',
  'rocket': 'Ракета',
  'ppo': 'ППО / взрыв',
  'moto': 'Мотоцикл',
  'car': 'Машина',
  'other': 'Другое',
  'ignore': 'Игнорировать',
};
const accent = Color(0xFF6EA8FE);
const danger = Color(0xFFF25555);
const ok = Color(0xFF3ECF8E);

Color hexColor(String h) => Color(int.parse(h.substring(1), radix: 16) | 0xFF000000);
String colorHex(Color c) => '#${(c.toARGB32() & 0xFFFFFF).toRadixString(16).padLeft(6, '0')}';

Future<void> loadClasses() async {
  try {
    final d = await Api.get('/api/classes') as Map;
    classNames.clear();
    classColors.clear();
    classKinds.clear();
    classTransient.clear();
    classBuiltin.clear();
    for (final c in (d['items'] as List).cast<Map>()) {
      final k = c['key'] as String;
      classNames[k] = c['name'] as String;
      classColors[k] = hexColor(c['color'] as String);
      classKinds[k] = c['kind'] as String;
      classTransient[k] = c['transient'] == true;
      classBuiltin[k] = c['builtin'] == true;
    }
  } catch (_) {}
}

Color clsColor(String? k) => classColors[k] ?? Colors.grey;
String clsName(String? k) => classNames[k] ?? (k ?? '—');

DateTime ts(num t) => DateTime.fromMillisecondsSinceEpoch((t * 1000).round());
String two(int v) => v.toString().padLeft(2, '0');
String hm(num t) {
  final d = ts(t);
  return '${two(d.hour)}:${two(d.minute)}';
}

String hms(num t) {
  final d = ts(t);
  return '${two(d.hour)}:${two(d.minute)}:${two(d.second)}';
}

String dhm(num t) {
  final d = ts(t);
  return '${two(d.day)}.${two(d.month)} ${hm(t)}';
}

String ago(num t) {
  final s = DateTime.now().difference(ts(t)).inSeconds;
  if (s < 60) return '$s с назад';
  if (s < 3600) return '${s ~/ 60} мин назад';
  if (s < 86400) return '${s ~/ 3600} ч назад';
  return dhm(t);
}

/// Карточка-секция с заголовком.
class Section extends StatelessWidget {
  final String? title;
  final Widget child;
  final Widget? trailing;
  final Color? color;
  final EdgeInsets padding;

  const Section({super.key, this.title, required this.child, this.trailing, this.color, this.padding = const EdgeInsets.all(14)});

  @override
  Widget build(BuildContext context) => Card(
        color: color,
        margin: const EdgeInsets.symmetric(vertical: 6),
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
        child: Padding(
          padding: padding,
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            if (title != null)
              Padding(
                padding: const EdgeInsets.only(bottom: 10),
                child: Row(children: [
                  Expanded(
                      child: Text(title!.toUpperCase(),
                          style: Theme.of(context).textTheme.labelMedium?.copyWith(letterSpacing: 1.1, color: Theme.of(context).hintColor))),
                  ?trailing,
                ]),
              ),
            child,
          ]),
        ),
      );
}

/// Чип класса: цветная точка + название (цвет никогда не единственный признак).
class ClassChip extends StatelessWidget {
  final String? cls;
  final String? text;
  final bool dense;

  const ClassChip(this.cls, {super.key, this.text, this.dense = false});

  @override
  Widget build(BuildContext context) => Container(
        padding: EdgeInsets.symmetric(horizontal: dense ? 8 : 10, vertical: dense ? 3 : 5),
        decoration: BoxDecoration(color: clsColor(cls).withValues(alpha: .16), borderRadius: BorderRadius.circular(99)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          Container(width: 8, height: 8, decoration: BoxDecoration(color: clsColor(cls), shape: BoxShape.circle)),
          const SizedBox(width: 6),
          Text(text ?? clsName(cls), style: TextStyle(fontSize: dense ? 12 : 13)),
        ]),
      );
}

/// Полоска «процент с порогом».
class ScoreBar extends StatelessWidget {
  final double value; // 0..100
  final double? threshold;
  final Color color;

  const ScoreBar({super.key, required this.value, this.threshold, required this.color});

  @override
  Widget build(BuildContext context) => LayoutBuilder(
        builder: (context, c) => SizedBox(
          height: 10,
          child: Stack(children: [
            Container(decoration: BoxDecoration(color: Colors.white10, borderRadius: BorderRadius.circular(5))),
            AnimatedContainer(
              duration: const Duration(milliseconds: 350),
              width: c.maxWidth * (value.clamp(0, 100) / 100),
              decoration: BoxDecoration(color: color, borderRadius: BorderRadius.circular(5)),
            ),
            if (threshold != null) Positioned(left: c.maxWidth * threshold! / 100 - 1, top: 0, bottom: 0, child: Container(width: 2, color: Colors.white54)),
          ]),
        ),
      );
}

/// Простой линейный график (одна серия — одна шкала), с подписями времени.
class LineSpark extends StatelessWidget {
  final List<FlSpot> spots;
  final Color color;
  final double? minY, maxY;
  final double height;
  final String Function(double)? yLabel;
  final bool area;
  final List<HorizontalLine> lines;

  const LineSpark(
      {super.key,
      required this.spots,
      required this.color,
      this.minY,
      this.maxY,
      this.height = 120,
      this.yLabel,
      this.area = true,
      this.lines = const []});

  @override
  Widget build(BuildContext context) {
    if (spots.length < 2) return SizedBox(height: height, child: const Center(child: Text('данных пока мало', style: TextStyle(color: Colors.white38))));
    final x0 = spots.first.x, x1 = spots.last.x;
    return SizedBox(
      height: height,
      child: LineChart(LineChartData(
        minX: x0,
        maxX: x1,
        minY: minY,
        maxY: maxY,
        clipData: const FlClipData.all(),
        gridData: FlGridData(
            drawVerticalLine: false, getDrawingHorizontalLine: (_) => const FlLine(color: Colors.white10, strokeWidth: 1)),
        borderData: FlBorderData(show: false),
        extraLinesData: ExtraLinesData(horizontalLines: lines),
        lineTouchData: LineTouchData(
          touchTooltipData: LineTouchTooltipData(
            getTooltipColor: (_) => Colors.black87,
            getTooltipItems: (items) => [
              for (final it in items)
                LineTooltipItem('${hms(it.x)}\n${yLabel != null ? yLabel!(it.y) : it.y.toStringAsFixed(1)}',
                    const TextStyle(color: Colors.white, fontSize: 12))
            ],
          ),
        ),
        titlesData: FlTitlesData(
          topTitles: const AxisTitles(sideTitles: SideTitles(showTitles: false)),
          rightTitles: const AxisTitles(sideTitles: SideTitles(showTitles: false)),
          leftTitles: AxisTitles(
              sideTitles: SideTitles(
                  showTitles: true,
                  reservedSize: 34,
                  getTitlesWidget: (v, m) => Text(yLabel != null ? yLabel!(v) : v.round().toString(), style: const TextStyle(fontSize: 10, color: Colors.white54)))),
          bottomTitles: AxisTitles(
              sideTitles: SideTitles(
                  showTitles: true,
                  reservedSize: 18,
                  interval: ((x1 - x0) / 3).clamp(1, double.infinity),
                  getTitlesWidget: (v, m) => Text(hm(v), style: const TextStyle(fontSize: 10, color: Colors.white54)))),
        ),
        lineBarsData: [
          LineChartBarData(
            spots: spots,
            color: color,
            barWidth: 2,
            isCurved: true,
            curveSmoothness: .2,
            preventCurveOverShooting: true,
            dotData: const FlDotData(show: false),
            belowBarData: BarAreaData(show: area, color: color.withValues(alpha: .15)),
          ),
        ],
      )),
    );
  }
}
