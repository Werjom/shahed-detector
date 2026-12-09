// Вкладка «Сейчас»: главный статус, живые графики, алгоритмы, тревога, сводка за ночь, неподтверждённое.
import 'dart:async';

import 'package:fl_chart/fl_chart.dart';
import 'package:flutter/material.dart';

import '../core.dart';
import 'common.dart';
import 'journal.dart';
import 'wake.dart';

class NowPage extends StatefulWidget {
  final String link;
  final bool active; // приложение на экране и вкладка «Сейчас» открыта

  const NowPage({super.key, required this.link, this.active = true});

  @override
  State<NowPage> createState() => _NowPageState();
}

class _NowPageState extends State<NowPage> {
  Map? live, alert, night;
  List incidents = [];
  String? err;
  Timer? _t;
  int _tick = 0;

  @override
  void initState() {
    super.initState();
    _load();
    _t = Timer.periodic(const Duration(seconds: 4), (_) {
      if (widget.active) _load(); // свёрнуто или другая вкладка — не дёргаем сеть
    });
  }

  @override
  void didUpdateWidget(NowPage old) {
    super.didUpdateWidget(old);
    if (widget.active && !old.active) {
      _tick = 0;
      _load(); // вернулись на экран — сразу свежие данные
    }
  }

  @override
  void dispose() {
    _t?.cancel();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final l = await Api.get('/api/phone/live') as Map;
      Map? a = alert, n = night;
      List inc = incidents;
      if (_tick % 5 == 0) {
        a = await Api.get('/api/alert') as Map;
        final now = DateTime.now().millisecondsSinceEpoch / 1000;
        n = await Api.get('/api/stats/summary?from=${now - 12 * 3600}&to=$now') as Map;
        inc = await Api.get('/api/incidents?limit=30') as List;
      }
      _tick++;
      if (mounted) {
        setState(() {
          live = l;
          alert = a;
          night = n;
          incidents = inc;
          err = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => err = '$e');
    }
  }

  @override
  Widget build(BuildContext context) {
    final l = live;
    return RefreshIndicator(
      onRefresh: () async {
        _tick = 0;
        await _load();
      },
      child: ListView(padding: const EdgeInsets.fromLTRB(14, 10, 14, 30), children: [
        _linkRow(),
        if (l == null)
          Padding(padding: const EdgeInsets.all(40), child: Center(child: err == null ? const CircularProgressIndicator() : Text('Нет связи с сервером.\n$err', textAlign: TextAlign.center)))
        else ...[
          WakeCard(wake: l['wake'] as Map?, delivery: l['delivery'] as Map?, onChanged: () {
            _tick = 0;
            _load();
          }),
          _hero(l),
          _charts(l),
          _algos(l),
          if (alert != null) _alert(alert!),
          if (night != null) _night(night!),
          _open(),
        ],
      ]),
    );
  }

  Widget _linkRow() => Row(children: [
        Icon(Icons.circle, size: 10, color: widget.link == 'на связи' ? ok : Colors.orangeAccent),
        const SizedBox(width: 6),
        Expanded(child: Text('фон: ${widget.link}', style: const TextStyle(fontSize: 12, color: Colors.white54))),
        if (live != null) Text(live!['mode'] == 'night' ? '🌙 ночь' : '☀ день', style: const TextStyle(fontSize: 12, color: Colors.white54)),
      ]);

  // --- главный статус
  Widget _hero(Map l) {
    final a = l['alert'] as Map;
    final best = l['best'] as Map?;
    final thr = (l['threshold'] as num).toDouble();
    final hit = best != null && (best['score'] as num) >= thr && classKinds[best['label']] == 'threat';
    final online = l['online'] == true;
    final alarm = a['active'] == true;
    final (Color bg, String title, String sub) = !online
        ? (const Color(0xFF4A3A10), '🎙 Микрофон молчит', 'звук с балкона не приходит')
        : hit
            ? (clsColor(best['label'] as String).withValues(alpha: .35), 'Похоже на ${clsName(best['label'] as String)}', '${(best['score'] as num).round()}% · ${l['main_title']}')
            : alarm
                ? (const Color(0xFF4F1C1C), '🚨 Тревога', 'на балконе ничего похожего')
                : (const Color(0xFF15322A), '✓ Тихо', 'тревоги нет, ничего похожего');
    final run = l['run'] as Map?;
    return Section(
      color: bg,
      padding: const EdgeInsets.all(18),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(title, style: const TextStyle(fontSize: 30, fontWeight: FontWeight.w800, height: 1.1)),
        const SizedBox(height: 6),
        Text(sub, style: const TextStyle(fontSize: 14, color: Colors.white70)),
        if (hit && run?['label'] != null) Text('держится ${(run!['sec'] as num).round()} с', style: const TextStyle(fontSize: 14, color: Colors.white70)),
        const SizedBox(height: 12),
        Wrap(spacing: 8, runSpacing: 6, children: [
          _pill(online ? Icons.mic : Icons.mic_off, online ? 'слушает' : 'нет звука', online ? ok : Colors.orangeAccent),
          if (l['rssi'] != null) _pill(Icons.wifi, '${l['rssi']} дБм', (l['rssi'] as num) > -70 ? ok : Colors.orangeAccent),
          if (l['excess'] != null) _pill(Icons.graphic_eq, '${(l['excess'] as num) > 0 ? '+' : ''}${l['excess']} дБ над фоном', Colors.white70),
          if (alarm) _pill(Icons.warning_amber, 'тревога', danger),
        ]),
      ]),
    );
  }

  Widget _pill(IconData i, String t, Color c) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
        decoration: BoxDecoration(color: Colors.black26, borderRadius: BorderRadius.circular(99)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [Icon(i, size: 15, color: c), const SizedBox(width: 5), Text(t, style: const TextStyle(fontSize: 12))]),
      );

  // --- живые графики
  Widget _charts(Map l) {
    final lv = (l['levels'] as List).cast<Map>();
    final hist = (l['history'] as List).cast<Map>();
    final thr = (l['threshold'] as num).toDouble();
    final level = [for (final x in lv) FlSpot((x['t'] as num).toDouble(), (x['db'] as num).toDouble())];
    final conf = [for (final h in hist) FlSpot((h['t'] as num).toDouble(), ((h['score'] as num?) ?? 0).toDouble())];
    return Section(
      title: 'Последние 10 минут',
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        const Text('Громкость, дБ', style: TextStyle(fontSize: 13, color: Colors.white70)),
        LineSpark(spots: level, color: accent, height: 110, yLabel: (v) => v.round().toString()),
        const SizedBox(height: 14),
        Text('Уверенность главного алгоритма, % (линия — порог ${thr.round()}%)', style: const TextStyle(fontSize: 13, color: Colors.white70)),
        LineSpark(
          spots: conf,
          color: danger,
          minY: 0,
          maxY: 100,
          height: 110,
          yLabel: (v) => '${v.round()}',
          lines: [HorizontalLine(y: thr, color: Colors.white38, strokeWidth: 1, dashArray: [4, 4])],
        ),
      ]),
    );
  }

  // --- алгоритмы
  Widget _algos(Map l) {
    final d = (l['dets'] as Map).cast<String, dynamic>();
    final thr = (l['threshold'] as num).toDouble();
    return Section(
      title: 'Алгоритмы',
      trailing: Text('★ главный', style: TextStyle(fontSize: 12, color: Theme.of(context).hintColor)),
      child: Column(children: [
        for (final e in d.entries)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 5),
            child: Row(children: [
              SizedBox(
                  width: 128,
                  child: Text('${e.value['title']}${e.key == l['main'] ? ' ★' : ''}',
                      style: TextStyle(fontSize: 13, fontWeight: e.key == l['main'] ? FontWeight.w700 : FontWeight.w400))),
              Expanded(
                  child: ScoreBar(
                      value: ((e.value['score'] as num?) ?? 0).toDouble(), threshold: thr, color: clsColor(e.value['best'] as String?))),
              const SizedBox(width: 8),
              SizedBox(
                width: 96,
                child: Text(
                  e.value['best'] == null ? 'ничего' : '${clsName(e.value['best'] as String)} ${((e.value['score'] as num?) ?? 0).round()}%',
                  style: const TextStyle(fontSize: 12),
                  textAlign: TextAlign.right,
                ),
              ),
            ]),
          ),
      ]),
    );
  }

  // --- тревога
  Widget _alert(Map a) {
    final active = a['active'] == true;
    final threats = (a['threats'] as List).cast<Map>();
    final near = (a['near'] as List).cast<Map>();
    final feed = (a['feed'] as List).cast<Map>().where((p) => p['rel'] == true).take(4).toList();
    return Section(
      title: 'Тревога',
      color: active ? const Color(0xFF3A1717) : null,
      trailing: Text((a['cfg'] as Map)['oblast'] as String? ?? '', style: const TextStyle(fontSize: 12, color: Colors.white54)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text(active ? '🚨 Идёт${a['since'] != null ? ' с ${hm(a['since'] as num)}' : ''}' : '✓ Тревоги нет',
            style: TextStyle(fontSize: 20, fontWeight: FontWeight.w800, color: active ? danger : ok)),
        if (threats.isNotEmpty) ...[
          const SizedBox(height: 8),
          Wrap(spacing: 6, runSpacing: 6, children: [for (final t in threats) ClassChip('shahed', text: t['name'] as String, dense: true)]),
        ],
        for (final n in near)
          Container(
            margin: const EdgeInsets.only(top: 8),
            padding: const EdgeInsets.all(10),
            decoration: BoxDecoration(color: danger.withValues(alpha: .2), borderRadius: BorderRadius.circular(10), border: Border.all(color: danger)),
            child: Text('⚠ РЯДОМ: ${n['text']}'),
          ),
        if (feed.isNotEmpty) ...[
          const SizedBox(height: 10),
          for (final p in feed)
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 3),
              child: Text.rich(TextSpan(children: [
                TextSpan(text: '${hm(p['t'] as num)}  ', style: const TextStyle(color: Colors.white54)),
                TextSpan(text: p['text'] as String),
              ]), style: const TextStyle(fontSize: 13), maxLines: 3, overflow: TextOverflow.ellipsis),
            ),
        ],
      ]),
    );
  }

  // --- сводка за 12 ч
  Widget _night(Map n) {
    final cls = (n['events_by_class'] as Map? ?? {}).cast<String, dynamic>();
    Widget tile(String v, String k) => Expanded(
          child: Column(children: [
            Text(v, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800)),
            Text(k, style: const TextStyle(fontSize: 11, color: Colors.white54), textAlign: TextAlign.center),
          ]),
        );
    return Section(
      title: 'Последние 12 часов',
      child: Column(children: [
        Row(children: [
          tile('${n['events']}', 'событий'),
          tile('${n['alerts']}', 'тревог'),
          tile('${n['alert_hours']} ч', 'под тревогой'),
          tile('${n['online_pct'] ?? '—'}%', 'звук шёл'),
        ]),
        if (cls.isNotEmpty) ...[
          const SizedBox(height: 12),
          Wrap(spacing: 6, runSpacing: 6, children: [for (final e in cls.entries) ClassChip(e.key, text: '${clsName(e.key)} ${e.value}', dense: true)]),
        ],
      ]),
    );
  }

  // --- неподтверждённые
  Widget _open() {
    final open = incidents.where((i) => i['acked'] == null && i['test'] != true).take(5).toList();
    return Section(
      title: 'Срабатывания',
      trailing: TextButton(
          onPressed: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const JournalPage())), child: const Text('журнал →')),
      child: open.isEmpty
          ? const Text('Всё подтверждено 👍', style: TextStyle(color: Colors.white54))
          : Column(children: [for (final i in open) IncidentTile(inc: i, onDone: () => _load())]),
    );
  }
}
