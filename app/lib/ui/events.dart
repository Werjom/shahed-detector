// Вкладка «События»: лента моментов, которые сервер счёл важными, с прослушиванием и разметкой в один тап.
// Разметка — главное топливо для обучения: чем больше, тем меньше ложных.
import 'package:audioplayers/audioplayers.dart';
import 'package:flutter/material.dart';

import '../core.dart';
import 'common.dart';

class EventsPage extends StatefulWidget {
  const EventsPage({super.key});

  @override
  State<EventsPage> createState() => _EventsPageState();
}

class _EventsPageState extends State<EventsPage> {
  List items = [];
  int total = 0;
  bool onlyNew = true;
  int days = 1;
  String? playing;
  String? err;
  final player = AudioPlayer();
  String server = defaultServer;

  @override
  void initState() {
    super.initState();
    Prefs.server().then((s) => server = s);
    player.onPlayerComplete.listen((_) => setState(() => playing = null));
    _load();
  }

  @override
  void dispose() {
    player.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    await loadClasses();
    try {
      final now = DateTime.now().millisecondsSinceEpoch / 1000;
      final d = await Api.get('/api/events?from=${now - days * 86400}&limit=150&unreviewed=${onlyNew ? 1 : ''}') as Map;
      if (mounted) {
        setState(() {
          items = d['items'] as List;
          total = d['total'] as int;
          err = null;
        });
      }
    } catch (e) {
      if (mounted) setState(() => err = '$e');
    }
  }

  Future<void> _play(Map e) async {
    final id = e['id'] as String;
    if (playing == id) {
      await player.stop();
      setState(() => playing = null);
      return;
    }
    await player.stop();
    setState(() => playing = id);
    await player.play(UrlSource('$server/ev/$id.ogg'));
  }

  Future<void> _label(Map e, String? k) async {
    final label = e['label'] == k ? null : k;
    final r = await Api.send('PATCH', '/api/events/${e['id']}', {'label': label}) as Map;
    setState(() {
      e['label'] = r['label'];
      if (onlyNew && label != null) {
        Future.delayed(const Duration(milliseconds: 500), () {
          if (mounted) setState(() => items.remove(e));
        });
      }
    });
  }

  String _why(Map e) {
    final r = (e['reasons'] as Map?) ?? {};
    final p = <String>[];
    if (r['class'] != null) p.add('похоже: ${clsName((r['class'] as Map)['label'] as String)} ${((r['class'] as Map)['score'] as num).round()}%');
    if (r['loud'] != null) p.add('🔊 +${r['loud']} дБ');
    if (r['impulse'] != null) p.add('💥 ×${r['impulse']}');
    if (r['tonal'] != null) p.add('〰 гул ${r['tonal']} Гц');
    return p.join(' · ');
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(12, 10, 12, 30), children: [
          Wrap(spacing: 8, runSpacing: 6, crossAxisAlignment: WrapCrossAlignment.center, children: [
            SegmentedButton<int>(
              segments: const [ButtonSegment(value: 1, label: Text('сутки')), ButtonSegment(value: 3, label: Text('3 дня')), ButtonSegment(value: 7, label: Text('неделя'))],
              selected: {days},
              onSelectionChanged: (s) {
                setState(() => days = s.first);
                _load();
              },
            ),
            FilterChip(
                label: const Text('только неразобранные'),
                selected: onlyNew,
                onSelected: (v) {
                  setState(() => onlyNew = v);
                  _load();
                }),
          ]),
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: Text(err ?? '$total событий${onlyNew ? ' ждут разметки' : ''} · ▶ слушать, кнопка — поставить класс',
                style: const TextStyle(fontSize: 12, color: Colors.white54)),
          ),
          for (final e in items.cast<Map>()) _card(e),
        ]),
      );

  Widget _card(Map e) {
    final id = e['id'] as String;
    return Section(
      padding: const EdgeInsets.fromLTRB(12, 10, 12, 12),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          IconButton.filledTonal(onPressed: () => _play(e), icon: Icon(playing == id ? Icons.stop : Icons.play_arrow)),
          const SizedBox(width: 10),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text('${hms(e['t0'] as num)}  ${e['mode'] == 'night' ? '🌙' : '☀'}${e['alert'] == true ? ' 🚨' : ''}',
                  style: const TextStyle(fontWeight: FontWeight.w700, fontSize: 16)),
              Text('${dhm(e['t0'] as num).substring(0, 5)} · ${e['dur']} с · пик ${e['peak']} дБ', style: const TextStyle(fontSize: 12, color: Colors.white54)),
            ]),
          ),
        ]),
        const SizedBox(height: 6),
        Text(_why(e), style: const TextStyle(fontSize: 13)),
        const SizedBox(height: 8),
        ClipRRect(
          borderRadius: BorderRadius.circular(8),
          child: Image.network('$server/ev/$id.png', height: 70, width: double.infinity, fit: BoxFit.fill,
              errorBuilder: (_, _, _) => const SizedBox(height: 4)),
        ),
        const SizedBox(height: 8),
        Wrap(spacing: 6, runSpacing: 6, children: [
          for (final k in classNames.keys)
            ChoiceChip(
              label: Text(clsName(k), style: const TextStyle(fontSize: 12)),
              avatar: CircleAvatar(backgroundColor: clsColor(k), radius: 5),
              selected: e['label'] == k,
              onSelected: (_) => _label(e, k),
            ),
        ]),
      ]),
    );
  }
}
