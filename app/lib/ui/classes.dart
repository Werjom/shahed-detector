// Редактор классов: свои классы (Собака, Разговор, Сирена…), переименование и цвет встроенных.
import 'package:flutter/material.dart';

import '../core.dart';
import 'common.dart';

const _palette = [
  Color(0xFFF25555), Color(0xFFF5A524), Color(0xFFFFD166), Color(0xFF3ECF8E), Color(0xFF2EC4B6), Color(0xFF4EA8FE),
  Color(0xFF6E7CFF), Color(0xFFC77DFF), Color(0xFFFF7EB6), Color(0xFFA0522D), Color(0xFF9AA3B5), Color(0xFFE6E8EE),
];

class ClassesCard extends StatefulWidget {
  const ClassesCard({super.key});

  @override
  State<ClassesCard> createState() => _ClassesCardState();
}

class _ClassesCardState extends State<ClassesCard> {
  @override
  void initState() {
    super.initState();
    loadClasses().then((_) => mounted ? setState(() {}) : null);
  }

  Future<void> _edit(String? key) async {
    final isNew = key == null;
    final name = TextEditingController(text: isNew ? '' : classNames[key]);
    var color = isNew ? _palette[6] : clsColor(key);
    var kind = isNew ? 'noise' : (classKinds[key] ?? 'noise');
    var transient = isNew ? false : (classTransient[key] ?? false);
    final ok = await showDialog<String>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, set) => AlertDialog(
          title: Text(isNew ? 'Новый класс' : 'Класс'),
          content: SingleChildScrollView(
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: [
              TextField(controller: name, decoration: const InputDecoration(labelText: 'Название', hintText: 'напр. Собака')),
              const SizedBox(height: 14),
              Wrap(spacing: 8, runSpacing: 8, children: [
                for (final c in _palette)
                  GestureDetector(
                    onTap: () => set(() => color = c),
                    child: CircleAvatar(
                      radius: 15,
                      backgroundColor: c,
                      child: color.toARGB32() == c.toARGB32() ? const Icon(Icons.check, size: 16, color: Colors.black) : null,
                    ),
                  ),
              ]),
              if (key != 'ignore') ...[
                const SizedBox(height: 14),
                SegmentedButton<String>(
                  segments: const [ButtonSegment(value: 'noise', label: Text('🔇 помеха')), ButtonSegment(value: 'threat', label: Text('🚨 угроза'))],
                  selected: {kind},
                  onSelectionChanged: (s) => set(() => kind = s.first),
                ),
                const SizedBox(height: 6),
                Text(kind == 'threat' ? 'Угроза: может создавать события и будить (добавится в события дня и ночи).' : 'Помеха: не событие — нужна, чтобы отсекать ложные (собаки, разговоры, стройка…).',
                    style: const TextStyle(fontSize: 12, color: Colors.white54)),
                if (kind == 'threat')
                  SwitchListTile(
                    contentPadding: EdgeInsets.zero,
                    title: const Text('Взрывной'),
                    subtitle: const Text('сравнивать только сам удар; не бывает на уровне фона', style: TextStyle(fontSize: 12)),
                    value: transient,
                    onChanged: (v) => set(() => transient = v),
                  ),
              ],
            ]),
          ),
          actions: [
            if (!isNew && classBuiltin[key] != true)
              TextButton(onPressed: () => Navigator.pop(ctx, 'delete'), child: const Text('Удалить', style: TextStyle(color: danger))),
            TextButton(onPressed: () => Navigator.pop(ctx), child: const Text('Отмена')),
            FilledButton(onPressed: () => Navigator.pop(ctx, 'save'), child: const Text('Сохранить')),
          ],
        ),
      ),
    );
    try {
      if (ok == 'save') {
        final body = {'name': name.text.trim(), 'color': colorHex(color), 'kind': kind, 'transient': transient};
        isNew ? await Api.send('POST', '/api/classes', body) : await Api.send('PATCH', '/api/classes/$key', body);
      } else if (ok == 'delete' && mounted) {
        final to = await showDialog<String>(
          context: context,
          builder: (ctx) => SimpleDialog(
            title: Text('Удалить «${classNames[key]}»? Его шаблоны, события и клипы перенести в:'),
            children: [
              for (final e in classNames.entries.where((e) => e.key != key))
                SimpleDialogOption(onPressed: () => Navigator.pop(ctx, e.key), child: ClassChip(e.key)),
            ],
          ),
        );
        if (to != null) await Api.send('DELETE', '/api/classes/$key?move_to=$to');
      }
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Не получилось: $e')));
    }
    await loadClasses();
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) => Section(
        title: 'Классы звуков',
        trailing: TextButton.icon(onPressed: () => _edit(null), icon: const Icon(Icons.add, size: 18), label: const Text('новый')),
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          for (final k in classNames.keys)
            ListTile(
              dense: true,
              contentPadding: EdgeInsets.zero,
              leading: CircleAvatar(radius: 9, backgroundColor: clsColor(k)),
              title: Text(classNames[k]!),
              subtitle: Text([
                classKinds[k] == 'threat' ? '🚨 угроза' : classKinds[k] == 'ignore' ? 'фон' : '🔇 помеха',
                if (classTransient[k] == true) 'взрывной',
                if (classBuiltin[k] == true) 'встроенный',
              ].join(' · ')),
              trailing: const Icon(Icons.edit, size: 18),
              onTap: () => _edit(k),
            ),
          const Text('Помехи (собака, разговор, стройка) + шаблоны с ними — лучший способ убрать ложные срабатывания.',
              style: TextStyle(fontSize: 12, color: Colors.white54)),
        ]),
      );
}
