// Сценарии: список и конструктор (условия + действия). Хранятся и считаются на сервере.
import 'dart:convert';

import 'package:flutter/material.dart';

import 'core.dart';

class RulesPage extends StatefulWidget {
  const RulesPage({super.key});

  @override
  State<RulesPage> createState() => _RulesPageState();
}

class _RulesPageState extends State<RulesPage> {
  Map? meta;
  List rules = [];
  String? err;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    try {
      final m = await Api.get('/api/rules') as Map;
      setState(() {
        meta = m;
        rules = List.from(m['rules'] as List);
        err = null;
      });
    } catch (e) {
      setState(() => err = '$e');
    }
  }

  Future<void> _save() async {
    try {
      final m = await Api.send('PUT', '/api/rules', {'rules': rules}) as Map;
      setState(() => rules = List.from(m['rules'] as List));
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Не сохранилось: $e')));
    }
  }

  Future<void> _edit(Map? rule) async {
    final r = await Navigator.of(context).push<Map>(MaterialPageRoute(
        builder: (_) => RuleEditor(meta: meta!, rule: rule == null ? _blank() : jsonDecode(jsonEncode(rule)) as Map)));
    if (r == null) return;
    setState(() {
      if (r['_delete'] == true) {
        rules.removeWhere((x) => x['id'] == r['id']);
      } else {
        final i = rules.indexWhere((x) => x['id'] == r['id']);
        i >= 0 ? rules[i] = r : rules.add(r);
      }
    });
    await _save();
  }

  Map _blank() => {
        'id': DateTime.now().millisecondsSinceEpoch.toRadixString(36),
        'name': 'Новый сценарий',
        'enabled': true,
        'logic': 'all',
        'conditions': [],
        'actions': [
          {'type': 'notify', 'level': 'high', 'text': '{reasons}'}
        ],
        'cooldown_min': 10,
        'escalate': null,
      };

  @override
  Widget build(BuildContext context) {
    if (meta == null) {
      return Center(child: err == null ? const CircularProgressIndicator() : Padding(padding: const EdgeInsets.all(24), child: Text('Нет связи с сервером:\n$err')));
    }
    return Scaffold(
      floatingActionButton: FloatingActionButton.extended(onPressed: () => _edit(null), icon: const Icon(Icons.add), label: const Text('Сценарий')),
      body: RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(12, 12, 12, 90), children: [
          for (final r in rules)
            Card(
              child: ListTile(
                onTap: () => _edit(r as Map),
                title: Text(r['name'] as String),
                subtitle: Text(describe(r, meta!), maxLines: 4, overflow: TextOverflow.ellipsis),
                isThreeLine: true,
                trailing: Column(mainAxisSize: MainAxisSize.min, children: [
                  Switch(
                      value: r['enabled'] == true,
                      onChanged: (v) {
                        setState(() => r['enabled'] = v);
                        _save();
                      }),
                ]),
                onLongPress: () async {
                  await Api.send('POST', '/api/rules/${r['id']}/test');
                  if (context.mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Тест «${r['name']}» отправлен')));
                },
              ),
            ),
          const Padding(
            padding: EdgeInsets.all(8),
            child: Text('Тап — изменить · долгое нажатие — тест (выполнит действия сценария сейчас)', style: TextStyle(fontSize: 12, color: Colors.white54)),
          ),
        ]),
      ),
    );
  }
}

// ------------------------------------------------------------------ описания

String lab(Map meta, String k) => (meta['labels'] as Map)[k] as String? ?? k;

String condText(Map c, Map meta) {
  String cls(List? l) => (l ?? []).map((x) => lab(meta, x as String)).join('/');
  switch (c['type']) {
    case 'detect':
      final det = c['detector'] == 'main' ? 'главный' : c['detector'] == 'any' ? 'любой алгоритм' : (meta['detectors'] as Map)[c['detector']] ?? c['detector'];
      return 'похоже на ${cls(c['cls'] as List?)} (${c['min_score'] ?? 'порог режима'}%, $det) ≥ ${c['hold_s']} с';
    case 'events':
      return '≥ ${c['count']} событий${c['cls'] != null && (c['cls'] as List).isNotEmpty ? ' «${cls(c['cls'] as List)}»' : ''} за ${c['window_min']} мин';
    case 'loud':
      return 'громче фона на ${c['excess_db']} дБ';
    case 'alert':
      final t = (c['threats'] as List?) ?? [];
      return t.isEmpty ? 'идёт тревога' : 'тревога: ${t.map((x) => (meta['threats'] as Map)[x] ?? x).join('/')}';
    case 'near':
      return 'пишут про мои районы (${c['within_min']} мин)';
    case 'approach':
      return 'мотор приближается';
    case 'mode':
      return c['mode'] == 'night' ? 'ночной режим' : 'дневной режим';
    case 'time':
      return 'с ${c['from']} до ${c['to']}';
    case 'offline':
      return 'микрофон молчит ≥ ${c['sec']} с';
    case 'wake':
      return c['state'] == 'sleep' ? 'я сплю' : 'я не сплю';
  }
  return '${c['type']}';
}

String actText(Map a) => switch (a['type']) {
      'alarm' => '🚨 будильник',
      'notify' => a['level'] == 'high' ? '🔔 громкое уведомление' : '🔕 тихое уведомление',
      _ => '${a['type']}',
    };

String describe(Map r, Map meta) {
  final conds = (r['conditions'] as List).map((c) => condText(c as Map, meta)).join(r['logic'] == 'any' ? '  ИЛИ  ' : '  И  ');
  final acts = (r['actions'] as List).map((a) => actText(a as Map)).join(', ');
  final esc = r['escalate'] != null ? ' · не подтвердил за ${(r['escalate'] as Map)['after_s']} с → повтор' : '';
  return 'ЕСЛИ $conds\nТО $acts$esc · пауза ${r['cooldown_min']} мин${r['always'] == true ? ' · 🔔 будит всегда' : ''}';
}

// ------------------------------------------------------------------ конструктор

const condDefaults = {
  'detect': {'cls': ['shahed'], 'detector': 'main', 'min_score': null, 'hold_s': 10},
  'events': {'cls': ['ppo'], 'reasons': null, 'count': 3, 'window_min': 5},
  'loud': {'excess_db': 15, 'hold_s': 0},
  'alert': {'threats': null},
  'near': {'within_min': 10},
  'approach': {'hold_s': 5},
  'mode': {'mode': 'night'},
  'time': {'from': '22:00', 'to': '07:00'},
  'offline': {'sec': 60},
  'wake': {'state': 'sleep'},
};

class RuleEditor extends StatefulWidget {
  final Map meta;
  final Map rule;

  const RuleEditor({super.key, required this.meta, required this.rule});

  @override
  State<RuleEditor> createState() => _RuleEditorState();
}

class _RuleEditorState extends State<RuleEditor> {
  late Map r = widget.rule;
  late final nameCtl = TextEditingController(text: r['name'] as String);

  Map get meta => widget.meta;
  List get conds => r['conditions'] as List;
  List get acts => r['actions'] as List;

  @override
  Widget build(BuildContext context) {
    final esc = r['escalate'] as Map?;
    return Scaffold(
      appBar: AppBar(title: const Text('Сценарий'), actions: [
        IconButton(
            tooltip: 'Удалить',
            icon: const Icon(Icons.delete_outline),
            onPressed: () => Navigator.pop(context, {...r, '_delete': true})),
        IconButton(
            tooltip: 'Сохранить',
            icon: const Icon(Icons.check),
            onPressed: () => Navigator.pop(context, {...r, 'name': nameCtl.text.trim().isEmpty ? 'Сценарий' : nameCtl.text.trim()})),
      ]),
      body: ListView(padding: const EdgeInsets.all(16), children: [
        TextField(controller: nameCtl, decoration: const InputDecoration(labelText: 'Название')),
        SwitchListTile(contentPadding: EdgeInsets.zero, title: const Text('Включён'), value: r['enabled'] == true, onChanged: (v) => setState(() => r['enabled'] = v)),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('🔔 Будить всегда'),
          subtitle: const Text('даже если я «Не сплю» или на паузе — только для самого опасного'),
          value: r['always'] == true,
          onChanged: (v) => setState(() => r['always'] = v),
        ),
        const SizedBox(height: 8),
        Row(children: [
          Text('ЕСЛИ', style: Theme.of(context).textTheme.titleLarge),
          const Spacer(),
          SegmentedButton<String>(
            segments: const [ButtonSegment(value: 'all', label: Text('все')), ButtonSegment(value: 'any', label: Text('любое'))],
            selected: {r['logic'] as String? ?? 'all'},
            onSelectionChanged: (s) => setState(() => r['logic'] = s.first),
          ),
        ]),
        for (var i = 0; i < conds.length; i++) _condCard(i),
        OutlinedButton.icon(onPressed: _addCond, icon: const Icon(Icons.add), label: const Text('Условие')),
        const SizedBox(height: 16),
        Text('ТО', style: Theme.of(context).textTheme.titleLarge),
        for (var i = 0; i < acts.length; i++) _actCard(acts[i] as Map, () => setState(() => acts.removeAt(i))),
        OutlinedButton.icon(onPressed: () => _addAct(acts), icon: const Icon(Icons.add), label: const Text('Действие')),
        const SizedBox(height: 16),
        _slider('Пауза между срабатываниями', (r['cooldown_min'] as num).toDouble(), 0, 180, (v) => r['cooldown_min'] = v.round(), unit: 'мин'),
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: const Text('Эскалация'),
          subtitle: const Text('если не подтвердил — повторить'),
          value: esc != null,
          onChanged: (v) => setState(() => r['escalate'] = v
              ? {
                  'after_s': 45,
                  'actions': [
                    {'type': 'alarm', 'text': 'Повтор: ${nameCtl.text}'}
                  ]
                }
              : null),
        ),
        if (esc != null) ...[
          _slider('Через', (esc['after_s'] as num).toDouble(), 10, 300, (v) => esc['after_s'] = v.round(), unit: 'с'),
          for (var i = 0; i < (esc['actions'] as List).length; i++)
            _actCard((esc['actions'] as List)[i] as Map, () => setState(() => (esc['actions'] as List).removeAt(i))),
          TextButton.icon(onPressed: () => _addAct(esc['actions'] as List), icon: const Icon(Icons.add), label: const Text('Действие эскалации')),
        ],
        const SizedBox(height: 8),
        const Text('В тексте можно: {time} — время, {reasons} — почему сработало, {threats} — угрозы, {near} — сообщение про район, {rule} — название.',
            style: TextStyle(fontSize: 12, color: Colors.white54)),
        const SizedBox(height: 40),
      ]),
    );
  }

  // --- условия

  Future<void> _addCond() async {
    final t = await showModalBottomSheet<String>(
        context: context,
        builder: (_) => ListView(children: [
              for (final e in (meta['cond_types'] as Map).entries)
                ListTile(title: Text(e.value as String), onTap: () => Navigator.pop(context, e.key as String)),
            ]));
    if (t == null) return;
    setState(() => conds.add({'type': t, ...jsonDecode(jsonEncode(condDefaults[t])) as Map}));
  }

  Widget _condCard(int i) {
    final c = conds[i] as Map;
    final t = c['type'] as String;
    final children = <Widget>[
      Row(children: [
        Expanded(child: Text((meta['cond_types'] as Map)[t] as String? ?? t, style: const TextStyle(fontWeight: FontWeight.w700))),
        IconButton(icon: const Icon(Icons.close), onPressed: () => setState(() => conds.removeAt(i))),
      ]),
    ];
    switch (t) {
      case 'detect':
        children.addAll([
          _chips(meta['labels'] as Map, c, 'cls', skip: const ['ignore', 'other']),
          DropdownButton<String>(
            isExpanded: true,
            value: c['detector'] as String,
            items: [
              const DropdownMenuItem(value: 'main', child: Text('главный алгоритм')),
              const DropdownMenuItem(value: 'any', child: Text('любой алгоритм')),
              for (final e in (meta['detectors'] as Map).entries) DropdownMenuItem(value: e.key as String, child: Text(e.value as String)),
            ],
            onChanged: (v) => setState(() => c['detector'] = v),
          ),
          _slider('Совпадение не ниже (0 = порог режима)', ((c['min_score'] as num?) ?? 0).toDouble(), 0, 100,
              (v) => c['min_score'] = v.round() == 0 ? null : v.round(), unit: '%'),
          _slider('Держится', (c['hold_s'] as num).toDouble(), 0, 60, (v) => c['hold_s'] = v.round(), unit: 'с'),
        ]);
      case 'events':
        children.addAll([
          const Text('Класс (пусто — любой):', style: TextStyle(fontSize: 12)),
          _chips(meta['labels'] as Map, c, 'cls', skip: const ['ignore']),
          _slider('Сколько событий', (c['count'] as num).toDouble(), 1, 20, (v) => c['count'] = v.round()),
          _slider('За окно', (c['window_min'] as num).toDouble(), 1, 60, (v) => c['window_min'] = v.round(), unit: 'мин'),
        ]);
      case 'loud':
        children.add(_slider('Громче фона на', (c['excess_db'] as num).toDouble(), 3, 40, (v) => c['excess_db'] = v.round(), unit: 'дБ'));
      case 'alert':
        children.addAll([
          const Text('Угроза (пусто — любая тревога):', style: TextStyle(fontSize: 12)),
          _chips(meta['threats'] as Map, c, 'threats'),
        ]);
      case 'near':
        children.add(_slider('За последние', (c['within_min'] as num).toDouble(), 1, 60, (v) => c['within_min'] = v.round(), unit: 'мин'));
      case 'approach':
        children.add(_slider('Держится', ((c['hold_s'] as num?) ?? 5).toDouble(), 0, 60, (v) => c['hold_s'] = v.round(), unit: 'с'));
      case 'mode':
        children.add(SegmentedButton<String>(
          segments: const [ButtonSegment(value: 'night', label: Text('🌙 ночь')), ButtonSegment(value: 'day', label: Text('☀ день'))],
          selected: {c['mode'] as String},
          onSelectionChanged: (s) => setState(() => c['mode'] = s.first),
        ));
      case 'time':
        children.add(Row(children: [
          _timeBtn(c, 'from'),
          const Text('  —  '),
          _timeBtn(c, 'to'),
        ]));
      case 'offline':
        children.add(_slider('Нет звука дольше', (c['sec'] as num).toDouble(), 10, 600, (v) => c['sec'] = v.round(), unit: 'с'));
      case 'wake':
        children.add(SegmentedButton<String>(
          segments: const [ButtonSegment(value: 'sleep', label: Text('😴 сплю')), ButtonSegment(value: 'awake', label: Text('☀ не сплю'))],
          selected: {c['state'] as String? ?? 'sleep'},
          onSelectionChanged: (s) => setState(() => c['state'] = s.first),
        ));
    }
    return Card(child: Padding(padding: const EdgeInsets.fromLTRB(12, 4, 4, 8), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: children)));
  }

  Widget _timeBtn(Map c, String k) => OutlinedButton(
        onPressed: () async {
          final p = (c[k] as String).split(':');
          final t = await showTimePicker(context: context, initialTime: TimeOfDay(hour: int.parse(p[0]), minute: int.parse(p[1])));
          if (t != null) setState(() => c[k] = '${t.hour.toString().padLeft(2, '0')}:${t.minute.toString().padLeft(2, '0')}');
        },
        child: Text(c[k] as String),
      );

  Widget _chips(Map options, Map c, String key, {List<String> skip = const []}) {
    final sel = List<String>.from((c[key] as List?) ?? []);
    return Wrap(spacing: 6, children: [
      for (final e in options.entries.where((e) => !skip.contains(e.key)))
        FilterChip(
          label: Text(e.value as String),
          selected: sel.contains(e.key),
          onSelected: (v) => setState(() {
            v ? sel.add(e.key as String) : sel.remove(e.key);
            c[key] = sel.isEmpty ? null : sel;
          }),
        ),
    ]);
  }

  Widget _slider(String label, double v, double min, double max, void Function(double) set, {String unit = ''}) =>
      Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Text('$label: ${v.round()} $unit', style: const TextStyle(fontSize: 13)),
        Slider(value: v.clamp(min, max), min: min, max: max, divisions: (max - min).round(), onChanged: (x) => setState(() => set(x))),
      ]);

  // --- действия

  Future<void> _addAct(List list) async {
    final t = await showModalBottomSheet<String>(
        context: context,
        builder: (_) => ListView(shrinkWrap: true, children: [
              for (final e in (meta['action_types'] as Map).entries)
                ListTile(title: Text(e.value as String), onTap: () => Navigator.pop(context, e.key as String)),
            ]));
    if (t == null) return;
    setState(() => list.add(switch (t) {
          'alarm' => {'type': 'alarm', 'text': '{reasons}'},
          _ => {'type': 'notify', 'level': 'high', 'text': '{reasons}'},
        }));
  }

  Widget _actCard(Map a, VoidCallback remove) {
    final children = <Widget>[
      Row(children: [
        Expanded(child: Text(actText(a), style: const TextStyle(fontWeight: FontWeight.w700))),
        IconButton(icon: const Icon(Icons.close), onPressed: remove),
      ]),
    ];
    if (a['type'] == 'notify') {
      children.add(SegmentedButton<String>(
        segments: const [ButtonSegment(value: 'high', label: Text('громкое')), ButtonSegment(value: 'low', label: Text('тихое'))],
        selected: {a['level'] as String? ?? 'high'},
        onSelectionChanged: (s) => setState(() => a['level'] = s.first),
      ));
    }
    children.add(TextFormField(
      initialValue: a['text'] as String?,
      decoration: const InputDecoration(labelText: 'Текст'),
      maxLines: null,
      onChanged: (v) => a['text'] = v,
    ));
    return Card(child: Padding(padding: const EdgeInsets.fromLTRB(12, 4, 4, 12), child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: children)));
  }
}
