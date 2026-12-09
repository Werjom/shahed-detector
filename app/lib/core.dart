// Общее для интерфейса и фоновой службы: настройки, запросы к серверу, уведомления, действия сценариев.
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:http/http.dart' as http;
import 'package:shared_preferences/shared_preferences.dart';

// Задаётся при сборке: --dart-define=SHAHED_SERVER=https://... (см. tools/build_app.sh)
const defaultServer = String.fromEnvironment('SHAHED_SERVER', defaultValue: 'https://localhost:8450');

class Prefs {
  static Future<String> server() async {
    final p = await SharedPreferences.getInstance();
    await p.reload(); // фоновая служба — другой изолят, читаем свежее
    return p.getString('server') ?? defaultServer;
  }

  static Future<void> setServer(String v) async =>
      (await SharedPreferences.getInstance()).setString('server', v.trim().replaceAll(RegExp(r'/+$'), ''));
}

/// Настройки самого телефона (не сервера).
class Local {
  static Future<SharedPreferences> _p() async {
    final p = await SharedPreferences.getInstance();
    await p.reload();
    return p;
  }

  static Future<bool> vibrate() async => (await _p()).getBool('vibrate') ?? true;
  static Future<bool> quiet() async => (await _p()).getBool('quiet') ?? true; // показывать тихие уведомления
  static Future<String> theme() async => (await _p()).getString('theme') ?? 'dark';
  static Future<bool> insistent() async => (await _p()).getBool('insistent') ?? true; // сирена по кругу
  static Future<bool> fullscreen() async => (await _p()).getBool('fullscreen') ?? true; // будильник на весь экран
  static Future<int> autostop() async => (await _p()).getInt('autostop') ?? 5; // мин, 0 — не останавливать
  static Future<bool> service() async => (await _p()).getBool('service') ?? true; // держать связь в фоне
  static Future<void> set(String k, Object v) async {
    final p = await SharedPreferences.getInstance();
    if (v is bool) await p.setBool(k, v);
    if (v is String) await p.setString(k, v);
    if (v is int) await p.setInt(k, v);
  }
}

class Api {
  static Future<Uri> _u(String path) async => Uri.parse('${await Prefs.server()}$path');

  static Future<dynamic> get(String path) async {
    final r = await http.get(await _u(path)).timeout(const Duration(seconds: 10));
    if (r.statusCode != 200) throw Exception('${r.statusCode}: ${r.body}');
    return jsonDecode(utf8.decode(r.bodyBytes));
  }

  static Future<dynamic> send(String method, String path, [Object? body]) async {
    final req = http.Request(method, await _u(path))
      ..headers['Content-Type'] = 'application/json'
      ..body = jsonEncode(body ?? {});
    final r = await http.Response.fromStream(await req.send()).timeout(const Duration(seconds: 15));
    if (r.statusCode != 200) throw Exception('${r.statusCode}: ${utf8.decode(r.bodyBytes)}');
    return jsonDecode(utf8.decode(r.bodyBytes));
  }

  static Future<Map> delivery(Map set) async => await send('POST', '/api/delivery', set) as Map;

  static Future<Map> wake(String setting, [num? minutes]) async =>
      await send('POST', '/api/wake', {'setting': setting, 'minutes': ?minutes}) as Map;

  static Future<void> ack(String id, String verdict) =>
      send('POST', '/api/incidents/$id/ack', {'verdict': verdict, 'by': 'phone'});
}

// ------------------------------------------------------------------ уведомления

final notifications = FlutterLocalNotificationsPlugin();

const _alarmSound = UriAndroidNotificationSound('content://settings/system/alarm_alert');
const _vibe = [0, 800, 400, 800, 400, 800];

/// Нажатие кнопки в уведомлении, когда приложение закрыто (отдельный изолят).
@pragma('vm:entry-point')
void onBackgroundNotificationResponse(NotificationResponse r) => handleNotificationResponse(r);

Future<void> handleNotificationResponse(NotificationResponse r) async {
  final id = r.payload == null ? null : (jsonDecode(r.payload!) as Map)['id'] as String?;
  if (id == null) return;
  if (r.actionId == 'ack_ok' || r.actionId == 'ack_false') {
    await notifications.cancel(id: id.hashCode & 0x7fffffff);
    try {
      await Api.ack(id, r.actionId == 'ack_ok' ? 'ok' : 'false');
    } catch (_) {}
  }
}

class Notify {
  static bool _ready = false;

  static Future<void> init({DidReceiveNotificationResponseCallback? onTap}) async {
    if (_ready && onTap == null) return;
    await notifications.initialize(
      settings: const InitializationSettings(android: AndroidInitializationSettings('@mipmap/ic_launcher')),
      onDidReceiveNotificationResponse: onTap ?? handleNotificationResponse,
      onDidReceiveBackgroundNotificationResponse: onBackgroundNotificationResponse,
    );
    final a = notifications.resolvePlatformSpecificImplementation<AndroidFlutterLocalNotificationsPlugin>();
    await a?.createNotificationChannel(AndroidNotificationChannel('alarm', 'Будильник',
        description: 'Громкий сигнал: шахед/ППО рядом',
        importance: Importance.max,
        bypassDnd: true,
        sound: _alarmSound,
        audioAttributesUsage: AudioAttributesUsage.alarm,
        vibrationPattern: Int64List.fromList(_vibe)));
    // у Android вибрация задаётся каналом, поэтому второй канал — без неё
    await a?.createNotificationChannel(const AndroidNotificationChannel('alarm_nv', 'Будильник без вибрации',
        description: 'Громкий сигнал без вибрации',
        importance: Importance.max,
        bypassDnd: true,
        sound: _alarmSound,
        audioAttributesUsage: AudioAttributesUsage.alarm,
        enableVibration: false));
    await a?.createNotificationChannel(const AndroidNotificationChannel('high', 'Важное',
        description: 'Громкие уведомления', importance: Importance.high));
    await a?.createNotificationChannel(const AndroidNotificationChannel('low', 'Информация',
        description: 'Тихие уведомления', importance: Importance.low, playSound: false));
    _ready = true;
  }

  static Future<void> alarm(Map inc, String text) async {
    final id = inc['id'] as String;
    final vib = await Local.vibrate();
    final insistent = await Local.insistent();
    final full = await Local.fullscreen();
    final stop = await Local.autostop();
    await notifications.show(
      id: id.hashCode & 0x7fffffff,
      title: '🚨 ${inc['rule']}',
      body: text,
      payload: jsonEncode({'id': id, 'rule': inc['rule'], 'text': text, 'alarm': true}),
      notificationDetails: NotificationDetails(
        android: AndroidNotificationDetails(vib ? 'alarm' : 'alarm_nv', vib ? 'Будильник' : 'Будильник без вибрации',
            importance: Importance.max,
            enableVibration: vib,
            priority: Priority.max,
            category: AndroidNotificationCategory.alarm,
            fullScreenIntent: full,
            timeoutAfter: stop > 0 ? stop * 60000 : null,
            audioAttributesUsage: AudioAttributesUsage.alarm,
            sound: _alarmSound,
            vibrationPattern: vib ? Int64List.fromList(_vibe) : null,
            additionalFlags: insistent ? Int32List.fromList([4]) : null, // FLAG_INSISTENT: звук по кругу, пока не нажмёшь
            ongoing: true,
            autoCancel: false,
            visibility: NotificationVisibility.public,
            styleInformation: BigTextStyleInformation(text),
            actions: const [
              AndroidNotificationAction('ack_ok', '✅ Проснулся', cancelNotification: true),
              AndroidNotificationAction('ack_false', '❌ Ложная', cancelNotification: true),
            ]),
      ),
    );
  }

  static Future<void> message(Map inc, String text, {bool high = false}) async {
    final id = inc['id'] as String;
    await notifications.show(
      id: id.hashCode & 0x7fffffff,
      title: inc['rule'] as String?,
      body: text,
      payload: jsonEncode({'id': id, 'rule': inc['rule'], 'text': text}),
      notificationDetails: NotificationDetails(
        android: AndroidNotificationDetails(high ? 'high' : 'low', high ? 'Важное' : 'Информация',
            importance: high ? Importance.high : Importance.low,
            priority: high ? Priority.high : Priority.low,
            styleInformation: BigTextStyleInformation(text),
            actions: high ? const [AndroidNotificationAction('ack_ok', 'Понял', cancelNotification: true)] : null),
      ),
    );
  }

  static Future<void> info(String title, String text) async {
    await notifications.show(
        id: DateTime.now().millisecondsSinceEpoch & 0x7ffffff,
        title: title,
        body: text,
        notificationDetails: const NotificationDetails(
            android: AndroidNotificationDetails('low', 'Информация', importance: Importance.low)));
  }
}

/// Выполнить действия инцидента на телефоне (вызывается в фоновой службе).
Future<void> runActions(Map inc, List actions) async {
  for (final a in actions.cast<Map>()) {
    final text = (a['text'] as String?)?.trim().isNotEmpty == true ? a['text'] as String : (inc['reasons'] as List).join('; ');
    try {
      switch (a['type']) {
        case 'alarm':
          await Notify.alarm(inc, text);
        case 'notify':
          final high = a['level'] == 'high';
          if (high || await Local.quiet()) await Notify.message(inc, text, high: high);
      }
    } catch (e) {
      debugPrint('действие ${a['type']}: $e');
    }
  }
}
