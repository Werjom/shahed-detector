// Фоновая служба (foreground service): держит WebSocket с сервером и исполняет сценарии,
// даже когда приложение свёрнуто или экран выключен.
import 'dart:async';
import 'dart:convert';

import 'package:flutter_foreground_task/flutter_foreground_task.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import 'core.dart';

@pragma('vm:entry-point')
void startCallback() => FlutterForegroundTask.setTaskHandler(LinkHandler());

class LinkHandler extends TaskHandler {
  WebSocketChannel? _ch;
  StreamSubscription? _sub;
  DateTime _lastMsg = DateTime.fromMillisecondsSinceEpoch(0);
  bool _connecting = false;
  String _state = 'подключаюсь…';

  @override
  Future<void> onStart(DateTime timestamp, TaskStarter starter) async {
    await Notify.init();
    await _connect();
  }

  Future<void> _connect() async {
    if (_connecting) return;
    _connecting = true;
    try {
      await _sub?.cancel();
      await _ch?.sink.close();
      final base = await Prefs.server();
      final ws = base.replaceFirst(RegExp(r'^http'), 'ws');
      final ch = WebSocketChannel.connect(Uri.parse('$ws/ws/phone'));
      await ch.ready.timeout(const Duration(seconds: 15));
      _ch = ch;
      _lastMsg = DateTime.now();
      _sub = ch.stream.listen(_onMsg, onDone: _dropped, onError: (_) => _dropped(), cancelOnError: true);
      _setState('на связи');
    } catch (e) {
      _ch = null;
      _setState('нет связи с сервером (Tailscale включён?)');
    } finally {
      _connecting = false;
    }
  }

  void _dropped() {
    _ch = null;
    _setState('связь потеряна, переподключаюсь…');
  }

  String _shown = '';

  /// Обновлять постоянное уведомление только если текст реально поменялся (каждое обновление — работа системы).
  void _notif(String title, String text, [List<NotificationButton>? buttons]) {
    final key = '$title|$text|${buttons?.map((b) => b.id).join(',')}';
    if (key == _shown) return;
    _shown = key;
    FlutterForegroundTask.updateService(notificationTitle: title, notificationText: text, notificationButtons: buttons);
  }

  void _setState(String s, [String? extra]) {
    if (s == _state && extra == null) return;
    _state = s;
    _notif('Слухач: $s', extra ?? '');
    FlutterForegroundTask.sendDataToMain({'type': 'link', 'state': s});
  }

  Future<void> _onMsg(dynamic raw) async {
    _lastMsg = DateTime.now();
    final d = jsonDecode(raw as String) as Map;
    switch (d['type']) {
      case 'status':
        final a = d['alert'] as Map;
        final best = d['best'] as Map?;
        final parts = <String>[
          a['active'] == true ? '🚨 тревога${(a['threats'] as List).isNotEmpty ? ': ${(a['threats'] as List).join(', ')}' : ''}' : 'тревоги нет',
          d['online'] == true ? 'микрофон ок' : '⚠ микрофон молчит',
          if (best != null && (best['score'] as num) >= (d['threshold'] as num)) 'похоже: ${best['label']} ${(best['score'] as num).round()}%',
        ];
        final w = d['wake'] as Map?;
        final wake = w == null ? '' : '${w['name']}${w['until'] != null ? ' до ${_hm(w['until'] as num)}' : ''} · ';
        final alarmsOn = (d['delivery'] as Map?)?['alarms'] != false;
        if (!alarmsOn) parts.insert(0, '🔕 будильники выкл');
        _notif('Слухач: $wake$_state', parts.join(' · '), _buttons(w?['current'] as String?, alarmsOn));
        FlutterForegroundTask.sendDataToMain(d);
      case 'incident':
        final inc = d['incident'] as Map;
        await runActions(inc, d['actions'] as List);
        FlutterForegroundTask.sendDataToMain(d);
      case 'ack':
        final id = d['id'] as String;
        await notifications.cancel(id: id.hashCode & 0x7fffffff); // подтвердили в другом месте — гасим будильник
        FlutterForegroundTask.sendDataToMain(d);
      default:
        FlutterForegroundTask.sendDataToMain(d);
    }
  }

  @override
  void onRepeatEvent(DateTime timestamp) {
    // сервер шлёт статус при изменениях и минимум раз в минуту; тишина 3 мин — переподключаемся
    if (_ch == null || DateTime.now().difference(_lastMsg).inSeconds > 180) _connect();
  }

  static String _hm(num t) {
    final d = DateTime.fromMillisecondsSinceEpoch((t * 1000).round());
    return '${d.hour.toString().padLeft(2, '0')}:${d.minute.toString().padLeft(2, '0')}';
  }

  // в шторке у Android максимум 3 кнопки
  static List<NotificationButton> _buttons(String? cur, bool alarmsOn) => [
        cur == 'awake' ? const NotificationButton(id: 'sleep', text: '😴 Сплю') : const NotificationButton(id: 'awake60', text: '☀ Не сплю 1ч'),
        cur == 'pause' ? const NotificationButton(id: 'auto', text: '▶ Слушать') : const NotificationButton(id: 'pause30', text: '⏸ Пауза 30м'),
        alarmsOn ? const NotificationButton(id: 'alarms_off', text: '🔕 Будильн. выкл') : const NotificationButton(id: 'alarms_on', text: '🚨 Будильн. вкл'),
      ];

  @override
  void onNotificationButtonPressed(String id) async {
    try {
      switch (id) {
        case 'awake60':
          await Api.wake('awake', 60);
        case 'sleep':
          await Api.wake('sleep');
        case 'pause30':
          await Api.wake('pause', 30);
        case 'auto':
          await Api.wake('auto');
        case 'alarms_off':
          await Api.delivery({'alarms': false});
        case 'alarms_on':
          await Api.delivery({'alarms': true});
      }
    } catch (_) {}
  }

  @override
  void onReceiveData(Object data) {
    final d = data as Map;
    if (d['cmd'] == 'reconnect') {
      _connect();
    } else if (d['cmd'] == 'send' && _ch != null) {
      _ch!.sink.add(jsonEncode(d['msg']));
    }
  }

  @override
  Future<void> onDestroy(DateTime timestamp, bool isTimeout) async {
    await _sub?.cancel();
    await _ch?.sink.close();
  }
}

class Service {
  static void init() {
    FlutterForegroundTask.init(
      androidNotificationOptions: AndroidNotificationOptions(
        channelId: 'link',
        channelName: 'Связь с сервером',
        channelDescription: 'Постоянное уведомление: приложение слушает сервер',
        onlyAlertOnce: true,
      ),
      iosNotificationOptions: const IOSNotificationOptions(),
      foregroundTaskOptions: ForegroundTaskOptions(
        eventAction: ForegroundTaskEventAction.repeat(60000),
        autoRunOnBoot: true,
        autoRunOnMyPackageReplaced: true,
        allowWakeLock: false, // не держим процессор: входящее сообщение и так разбудит телефон
        allowWifiLock: false,
      ),
    );
  }

  static Future<void> start() async {
    if (await FlutterForegroundTask.isRunningService) {
      FlutterForegroundTask.sendDataToTask({'cmd': 'reconnect'});
      return;
    }
    await FlutterForegroundTask.startService(
      serviceId: 700,
      serviceTypes: [ForegroundServiceTypes.dataSync],
      notificationTitle: 'Слухач',
      notificationText: 'подключаюсь к серверу…',
      notificationButtons: const [NotificationButton(id: 'awake60', text: '☀ Не сплю 1 ч'), NotificationButton(id: 'pause30', text: '⏸ Пауза 30 мин')],
      callback: startCallback,
    );
  }

  static Future<void> stop() => FlutterForegroundTask.stopService();
}
