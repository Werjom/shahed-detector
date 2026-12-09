// Вкладка «Настройки»: сервер (режим, пороги, алгоритмы), телефон (вибрация, уведомления, тема), разрешения, проверка.
import 'package:flutter/material.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:permission_handler/permission_handler.dart';

import '../core.dart';
import '../service.dart';
import 'common.dart';
import 'classes.dart';
import 'journal.dart';

final themeMode = ValueNotifier<ThemeMode>(ThemeMode.dark);

Future<void> loadTheme() async {
  final t = await Local.theme();
  themeMode.value = t == 'light' ? ThemeMode.light : t == 'system' ? ThemeMode.system : ThemeMode.dark;
}

class SettingsPage extends StatefulWidget {
  const SettingsPage({super.key});

  @override
  State<SettingsPage> createState() => _SettingsPageState();
}

class _SettingsPageState extends State<SettingsPage> {
  final ctl = TextEditingController();
  Map? mode, dets, wake, delivery;
  bool insistent = true, fullscreen = true, serviceOn = true;
  int autostop = 5;
  Map<String, bool> perms = {};
  bool vibrate = true, quiet = true;
  String theme = 'dark';
  String? err;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    ctl.text = await Prefs.server();
    vibrate = await Local.vibrate();
    quiet = await Local.quiet();
    theme = await Local.theme();
    insistent = await Local.insistent();
    fullscreen = await Local.fullscreen();
    autostop = await Local.autostop();
    serviceOn = await Local.service();
    await _checkPerms();
    try {
      mode = await Api.get('/api/mode') as Map;
      wake = await Api.get('/api/wake') as Map;
      delivery = await Api.get('/api/delivery') as Map;
      dets = await Api.get('/api/detectors') as Map;
      err = null;
    } catch (e) {
      err = '$e';
    }
    if (mounted) setState(() {});
  }

  Future<void> _checkPerms() async {
    final notif = await FlutterForegroundTask.checkNotificationPermission();
    perms = {
      'Уведомления': notif == NotificationPermission.granted,
      'Не экономить батарею': await FlutterForegroundTask.isIgnoringBatteryOptimizations,
      'Звук поверх «Не беспокоить»': await Permission.accessNotificationPolicy.isGranted,
    };
  }

  Future<void> _requestAll() async {
    await FlutterForegroundTask.requestNotificationPermission();
    final a = notifications.resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>();
    await a?.requestNotificationsPermission();
    await a?.requestFullScreenIntentPermission();
    if (!await FlutterForegroundTask.isIgnoringBatteryOptimizations) await FlutterForegroundTask.requestIgnoreBatteryOptimization();
    await _checkPerms();
    if (mounted) setState(() {});
  }

  Future<void> _setMode(Map body) async {
    mode = await Api.send('POST', '/api/mode', body) as Map;
    if (mounted) setState(() {});
  }

  Future<void> _setDets(Map body) async {
    final d = await Api.send('POST', '/api/detectors', body) as Map;
    dets = {...?dets, ...d};
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) => RefreshIndicator(
        onRefresh: _load,
        child: ListView(padding: const EdgeInsets.fromLTRB(12, 10, 12, 40), children: [
          if (err != null) Section(child: Text('Нет связи с сервером: $err')),
          if (delivery != null) _deliveryCard(),
          const ClassesCard(),
          if (wake != null) _sleepCard(),
          if (mode != null) _modeCard(),
          if (dets != null) _detsCard(),
          _phoneCard(),
          _permsCard(),
          _serverCard(),
          Section(
            title: 'Ещё',
            child: Column(children: [
              ListTile(
                contentPadding: EdgeInsets.zero,
                leading: const Icon(Icons.history),
                title: const Text('Журнал срабатываний'),
                onTap: () => Navigator.of(context).push(MaterialPageRoute(builder: (_) => const JournalPage())),
              ),
              const ListTile(
                contentPadding: EdgeInsets.zero,
                leading: Icon(Icons.info_outline),
                title: Text('Слухач 3.4'),
                subtitle: Text('Будильник и сценарии для детектора шахедов. Сценарии считает сервер, телефон — будит.'),
              ),
            ]),
          ),
        ]),
      );

  // --- доставка (сервер, для всех телефонов)
  Widget _deliveryCard() {
    final d = delivery!;
    Future<void> set(String k, Object v) async {
      setState(() => d[k] = v);
      delivery = await Api.delivery({k: v});
      if (mounted) setState(() {});
    }

    Widget sw(String k, String title, String sub) => SwitchListTile(
          contentPadding: EdgeInsets.zero,
          title: Text(title),
          subtitle: Text(sub, style: const TextStyle(fontSize: 12)),
          value: d[k] == true,
          onChanged: (v) => set(k, v),
        );
    final maxA = (d['max_alarms_hour'] as num).toInt(), gap = (d['gap_s'] as num).toInt();
    return Section(
      title: 'Доставка',
      color: d['alarms'] == true ? null : const Color(0xFF2E2A14),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        SwitchListTile(
          contentPadding: EdgeInsets.zero,
          secondary: Text(d['alarms'] == true ? '🚨' : '🔕', style: const TextStyle(fontSize: 28)),
          title: const Text('Будильники', style: TextStyle(fontWeight: FontWeight.w800, fontSize: 17)),
          subtitle: Text(d['alarms'] == true ? 'сценарии могут будить сиреной' : 'выключены — вместо сирены громкое уведомление'),
          value: d['alarms'] == true,
          onChanged: (v) => set('alarms', v),
        ),
        sw('alarm_only_alert', 'Будить только во время тревоги', 'нет официальной тревоги — придёт уведомлением'),
        sw('high', 'Громкие уведомления', 'выкл — не присылать вообще'),
        sw('low', 'Тихие уведомления', 'выкл — не присылать вообще'),
        sw('low_not_sleeping', 'Тихие — не ночью', 'пока «Сплю», тихие не присылаю'),
        sw('escalation', 'Повторы (эскалация)', 'если не подтвердил — повторить'),
        Text('Не больше ${maxA == 0 ? '∞' : maxA} будильников в час', style: const TextStyle(fontSize: 13)),
        Slider(value: maxA.toDouble(), min: 0, max: 10, divisions: 10, onChanged: (v) => setState(() => d['max_alarms_hour'] = v.round()), onChangeEnd: (v) => set('max_alarms_hour', v.round())),
        Text('Интервал между уведомлениями: ${gap == 0 ? 'без ограничения' : '$gap с'}', style: const TextStyle(fontSize: 13)),
        Slider(value: gap.toDouble(), min: 0, max: 600, divisions: 20, onChanged: (v) => setState(() => d['gap_s'] = v.round()), onChangeEnd: (v) => set('gap_s', v.round())),
        const Text('Сценарии с «🔔 Будить всегда» и тесты эти правила не ограничивают.', style: TextStyle(fontSize: 12, color: Colors.white54)),
      ]),
    );
  }

  // --- часы сна (сервер): для «Моё состояние: Авто»
  Widget _sleepCard() {
    final w = wake!;
    Future<void> save(Map body) async {
      wake = await Api.send('POST', '/api/wake', body) as Map;
      if (mounted) setState(() {});
    }

    Widget timeBtn(String k) => OutlinedButton(
          onPressed: () async {
            final p = (w[k] as String).split(':');
            final t = await showTimePicker(context: context, initialTime: TimeOfDay(hour: int.parse(p[0]), minute: int.parse(p[1])));
            if (t != null) await save({k: '${two(t.hour)}:${two(t.minute)}'});
          },
          child: Text(w[k] as String, style: const TextStyle(fontSize: 18)),
        );
    return Section(
      title: 'Когда я сплю',
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Row(children: [const Text('😴 с  '), timeBtn('sleep_from'), const Text('  до  '), timeBtn('sleep_to')]),
        const SizedBox(height: 6),
        const Text('В «Авто»: в эти часы — «Сплю» (будильник будит), остальное время — «Не сплю» (громкие уведомления вместо будильника).',
            style: TextStyle(fontSize: 12, color: Colors.white54)),
        const SizedBox(height: 10),
        Text('После «✅ Проснулся» — «Не сплю» на ${w['ack_awake_min']} мин${w['ack_awake_min'] == 0 ? ' (выкл)' : ''}', style: const TextStyle(fontSize: 13)),
        Slider(
          value: ((w['ack_awake_min'] as num).toDouble()).clamp(0, 120),
          min: 0,
          max: 120,
          divisions: 12,
          onChanged: (v) => setState(() => w['ack_awake_min'] = v.round()),
          onChangeEnd: (v) => save({'ack_awake_min': v.round()}),
        ),
        const Text('Пока ты в коридоре, повторные срабатывания придут уведомлением, а не сиреной.', style: TextStyle(fontSize: 12, color: Colors.white54)),
      ]),
    );
  }

  // --- режим и пороги (сервер)
  Widget _modeCard() {
    final m = mode!;
    Widget thr(String k, String name) => Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          Text('$name: порог «похоже» ${(m[k] as Map)['threshold']}%', style: const TextStyle(fontSize: 13)),
          Slider(
            value: ((m[k] as Map)['threshold'] as num).toDouble(),
            min: 30,
            max: 95,
            divisions: 65,
            onChanged: (v) => setState(() => (m[k] as Map)['threshold'] = v.round()),
            onChangeEnd: (v) => _setMode({k: {'threshold': v.round()}}),
          ),
        ]);
    return Section(
      title: 'Режим',
      trailing: Text(m['current'] == 'night' ? 'сейчас 🌙' : 'сейчас ☀', style: const TextStyle(fontSize: 12)),
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        SegmentedButton<String>(
          segments: const [ButtonSegment(value: 'auto', label: Text('Авто')), ButtonSegment(value: 'day', label: Text('☀ День')), ButtonSegment(value: 'night', label: Text('🌙 Ночь'))],
          selected: {m['setting'] as String},
          onSelectionChanged: (s) => _setMode({'setting': s.first}),
        ),
        const SizedBox(height: 6),
        Text(
            m['boosted'] == true
                ? 'Идёт тревога → чувствительность как ночью'
                : 'Авто: ночь с ${m['night_from']}:00 до ${m['night_to']}:00, во время тревоги — как ночью',
            style: const TextStyle(fontSize: 12, color: Colors.white54)),
        const SizedBox(height: 10),
        thr('day', '☀ День'),
        thr('night', '🌙 Ночь'),
      ]),
    );
  }

  // --- алгоритмы (сервер)
  Widget _detsCard() {
    final d = dets!;
    final list = (d['list'] as List).cast<Map>();
    final en = (d['enabled'] as Map);
    return Section(
      title: 'Алгоритмы',
      child: RadioGroup<String>(
        groupValue: d['main'] as String,
        onChanged: (v) => _setDets({'main': v, 'enabled': {v: true}}),
        child: Column(children: [
        for (final x in list)
          ListTile(
            contentPadding: EdgeInsets.zero,
            leading: Radio<String>(value: x['name'] as String),
            title: Text(x['title'] as String),
            subtitle: Text('${d['main'] == x['name'] ? 'главный — будит · ' : ''}${x['ms']} мс/шаг', style: const TextStyle(fontSize: 12)),
            trailing: Switch(
              value: en[x['name']] == true,
              onChanged: d['main'] == x['name'] ? null : (v) => _setDets({'enabled': {x['name']: v}}),
            ),
          ),
        const Text('Кружок — главный (решает события и сценарии). Переключатель — работает ли алгоритм в тени.',
            style: TextStyle(fontSize: 12, color: Colors.white54)),
      ]),
      ),
    );
  }

  // --- телефон
  Widget _phoneCard() {
    Widget sw(String title, String sub, bool v, void Function(bool) f) =>
        SwitchListTile(contentPadding: EdgeInsets.zero, title: Text(title), subtitle: Text(sub, style: const TextStyle(fontSize: 12)), value: v, onChanged: f);
    return Section(
      title: 'Этот телефон',
      child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
        sw('Держать связь в фоне', serviceOn ? 'значок «Слухач» в шторке — сценарии дойдут всегда' : 'выкл — будильники и уведомления НЕ придут', serviceOn, (v) async {
          setState(() => serviceOn = v);
          await Local.set('service', v);
          v ? await Service.start() : await Service.stop();
        }),
        const Divider(),
        const Text('Будильник', style: TextStyle(fontWeight: FontWeight.w700)),
        sw('На весь экран', 'поверх блокировки, большие кнопки', fullscreen, (v) {
          setState(() => fullscreen = v);
          Local.set('fullscreen', v);
        }),
        sw('Сирена по кругу', insistent ? 'звучит, пока не нажмёшь' : 'один раз', insistent, (v) {
          setState(() => insistent = v);
          Local.set('insistent', v);
        }),
        sw('Вибрация', 'вместе со звуком', vibrate, (v) {
          setState(() => vibrate = v);
          Local.set('vibrate', v);
        }),
        Text('Автостоп сирены: ${autostop == 0 ? 'нет' : 'через $autostop мин'}', style: const TextStyle(fontSize: 13)),
        Slider(
            value: autostop.toDouble(),
            min: 0,
            max: 30,
            divisions: 30,
            onChanged: (v) => setState(() => autostop = v.round()),
            onChangeEnd: (v) => Local.set('autostop', v.round())),
        const Divider(),
        sw('Показывать тихие уведомления', 'на этом телефоне', quiet, (v) {
          setState(() => quiet = v);
          Local.set('quiet', v);
        }),
        const SizedBox(height: 6),
        SegmentedButton<String>(
          segments: const [ButtonSegment(value: 'dark', label: Text('Тёмная')), ButtonSegment(value: 'light', label: Text('Светлая')), ButtonSegment(value: 'system', label: Text('Системная'))],
          selected: {theme},
          onSelectionChanged: (s) {
            setState(() => theme = s.first);
            Local.set('theme', s.first);
            loadTheme();
          },
        ),
        const SizedBox(height: 12),
        const Text('Проверка', style: TextStyle(fontWeight: FontWeight.w700)),
        const SizedBox(height: 6),
        Wrap(spacing: 8, runSpacing: 8, children: [
          FilledButton.icon(
            onPressed: () => Notify.alarm({'id': 'local-test', 'rule': 'Проверка будильника'}, 'Так будет выглядеть будильник. Нажми «Проснулся».'),
            icon: const Icon(Icons.alarm),
            label: const Text('Будильник'),
          ),
          FilledButton.tonalIcon(
            onPressed: () => Notify.message({'id': 'local-test-h', 'rule': 'Проверка'}, 'Так выглядит громкое уведомление', high: true),
            icon: const Icon(Icons.notifications_active),
            label: const Text('Громкое'),
          ),
          OutlinedButton.icon(
            onPressed: () => Notify.message({'id': 'local-test-l', 'rule': 'Проверка'}, 'Так выглядит тихое уведомление'),
            icon: const Icon(Icons.notifications_none),
            label: const Text('Тихое'),
          ),
        ]),
      ]),
    );
  }

  Widget _permsCard() => Section(
        title: 'Разрешения',
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          for (final e in perms.entries)
            Row(children: [
              Icon(e.value ? Icons.check_circle : Icons.error, color: e.value ? ok : Colors.orangeAccent, size: 20),
              const SizedBox(width: 8),
              Text(e.key),
            ]),
          const SizedBox(height: 8),
          Wrap(spacing: 8, children: [
            FilledButton.tonal(onPressed: _requestAll, child: const Text('Запросить')),
            OutlinedButton(
                onPressed: () async {
                  await Permission.accessNotificationPolicy.request();
                  await _checkPerms();
                  if (mounted) setState(() {});
                },
                child: const Text('Поверх «Не беспокоить»')),
          ]),
          const SizedBox(height: 6),
          const Text('Ещё в настройках Android для «Слухач»: разреши автозапуск и отключи оптимизацию батареи — иначе ночью связь могут усыпить.',
              style: TextStyle(fontSize: 12, color: Colors.white54)),
        ]),
      );

  Widget _serverCard() => Section(
        title: 'Сервер',
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          TextField(controller: ctl, decoration: const InputDecoration(helperText: 'Нужен включённый Tailscale на телефоне')),
          const SizedBox(height: 8),
          FilledButton(
            onPressed: () async {
              await Prefs.setServer(ctl.text);
              await Service.start();
              await _load();
              if (mounted) ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Сохранено, переподключаюсь')));
            },
            child: const Text('Сохранить и переподключиться'),
          ),
        ]),
      );
}
