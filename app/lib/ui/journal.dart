// Журнал срабатываний сценариев + карточка срабатывания с подтверждением.
import 'package:flutter/material.dart';

import '../core.dart';
import 'common.dart';

class IncidentTile extends StatelessWidget {
  final Map inc;
  final Future<void> Function() onDone;

  const IncidentTile({super.key, required this.inc, required this.onDone});

  @override
  Widget build(BuildContext context) {
    final acked = inc['acked'] as Map?;
    return Card(
      margin: const EdgeInsets.symmetric(vertical: 4),
      child: ListTile(
        title: Text('${inc['test'] == true ? '[тест] ' : ''}${inc['rule']}'),
        subtitle: Text('${dhm(inc['t'] as num)} · ${(inc['reasons'] as List).join('; ')}'
            '${acked != null ? '\n${acked['verdict'] == 'false' ? '❌ ложная' : '✅ подтверждено'} ${hm(acked['t'] as num)}' : ''}'),
        isThreeLine: acked != null,
        trailing: acked != null
            ? null
            : Wrap(children: [
                IconButton(tooltip: 'Проснулся', icon: const Icon(Icons.check_circle, color: ok), onPressed: () => _ack('ok')),
                IconButton(tooltip: 'Ложная', icon: const Icon(Icons.cancel, color: danger), onPressed: () => _ack('false')),
              ]),
      ),
    );
  }

  Future<void> _ack(String v) async {
    await notifications.cancel(id: (inc['id'] as String).hashCode & 0x7fffffff);
    await Api.ack(inc['id'] as String, v);
    await onDone();
  }
}

class JournalPage extends StatefulWidget {
  const JournalPage({super.key});

  @override
  State<JournalPage> createState() => _JournalPageState();
}

class _JournalPageState extends State<JournalPage> {
  List items = [];

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final l = await Api.get('/api/incidents?limit=200') as List;
    if (mounted) setState(() => items = l);
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        appBar: AppBar(title: const Text('Журнал срабатываний')),
        body: RefreshIndicator(
          onRefresh: _load,
          child: items.isEmpty
              ? ListView(children: const [Padding(padding: EdgeInsets.all(24), child: Text('Сценарии ещё не срабатывали.'))])
              : ListView(padding: const EdgeInsets.all(12), children: [for (final i in items) IncidentTile(inc: i, onDone: _load)]),
        ),
      );
}
