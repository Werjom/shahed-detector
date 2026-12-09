// «Моё состояние»: сплю / не сплю / пауза / авто, с таймером. Меняет, как доставляются сценарии:
// «не сплю» — будильник становится громким уведомлением, «пауза» — ничего не присылаем (кроме «будить всегда»).
import 'package:flutter/material.dart';

import '../core.dart';
import 'common.dart';

class WakeCard extends StatelessWidget {
  final Map? wake;
  final Map? delivery;
  final VoidCallback onChanged;

  const WakeCard({super.key, required this.wake, this.delivery, required this.onChanged});

  static const _info = {
    'sleep': ('😴', 'Сплю', 'будильник будит'),
    'awake': ('☀', 'Не сплю', 'вместо будильника — громкое уведомление'),
    'pause': ('⏸', 'Пауза', 'ничего не присылаю, только пишу в журнал'),
  };

  Future<void> _set(BuildContext context, String setting, [num? minutes]) async {
    try {
      await Api.wake(setting, minutes);
      onChanged();
    } catch (e) {
      if (context.mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Не получилось: $e')));
    }
  }

  Future<void> _pick(BuildContext context, String setting) async {
    final opts = setting == 'pause'
        ? const [(15, '15 минут'), (30, '30 минут'), (60, '1 час'), (0, 'пока не включу')]
        : const [(30, '30 минут'), (60, '1 час'), (120, '2 часа'), (240, '4 часа'), (0, 'пока не переключу')];
    final m = await showModalBottomSheet<int>(
      context: context,
      builder: (_) => SafeArea(
        child: Column(mainAxisSize: MainAxisSize.min, children: [
          Padding(
              padding: const EdgeInsets.all(14),
              child: Text('${_info[setting]!.$1} ${_info[setting]!.$2} — на сколько?', style: Theme.of(context).textTheme.titleMedium)),
          for (final o in opts) ListTile(title: Text(o.$2), onTap: () => Navigator.pop(context, o.$1)),
        ]),
      ),
    );
    if (m == null || !context.mounted) return;
    await _set(context, setting, m == 0 ? null : m);
  }

  @override
  Widget build(BuildContext context) {
    final w = wake;
    if (w == null) return const SizedBox();
    final cur = w['current'] as String;
    final info = _info[cur]!;
    final until = w['until'] as num?;
    final auto = w['setting'] == 'auto';
    return Section(
      title: 'Моё состояние',
      trailing: auto
          ? Text('авто · сон ${w['sleep_from']}–${w['sleep_to']}', style: const TextStyle(fontSize: 12, color: Colors.white54))
          : TextButton(onPressed: () => _set(context, 'auto'), child: const Text('вернуть авто')),
      color: cur == 'pause' ? const Color(0xFF2E2A14) : null,
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [
          Text(info.$1, style: const TextStyle(fontSize: 34)),
          const SizedBox(width: 12),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(info.$2, style: const TextStyle(fontSize: 22, fontWeight: FontWeight.w800)),
              Text(info.$3 + (until != null ? ' · до ${hm(until)}' : auto ? ' · по расписанию' : ''),
                  style: const TextStyle(fontSize: 13, color: Colors.white70)),
            ]),
          ),
        ]),
        const SizedBox(height: 12),
        Row(children: [
          for (final s in ['sleep', 'awake', 'pause'])
            Expanded(
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 3),
                child: s == cur
                    ? FilledButton(onPressed: () => _pick(context, s), child: Text('${_info[s]!.$1} ${_info[s]!.$2}'))
                    : OutlinedButton(onPressed: () => _pick(context, s), child: Text('${_info[s]!.$1} ${_info[s]!.$2}')),
              ),
            ),
        ]),
        if (delivery != null) ...[
          const SizedBox(height: 6),
          SwitchListTile(
            contentPadding: EdgeInsets.zero,
            secondary: Text(delivery!['alarms'] == true ? '🚨' : '🔕', style: const TextStyle(fontSize: 26)),
            title: Text(delivery!['alarms'] == true ? 'Будильники включены' : 'Будильники выключены',
                style: const TextStyle(fontWeight: FontWeight.w700)),
            subtitle: Text(delivery!['alarms'] == true ? 'сценарии могут будить сиреной' : 'вместо сирены — громкое уведомление (кроме «будить всегда»)'),
            value: delivery!['alarms'] == true,
            onChanged: (v) async {
              await Api.delivery({'alarms': v});
              onChanged();
            },
          ),
        ],
      ]),
    );
  }
}
