import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_foreground_task/flutter_foreground_task.dart';

import 'core.dart';
import 'rules.dart';
import 'service.dart';
import 'ui/common.dart';
import 'ui/events.dart';
import 'ui/now.dart';
import 'ui/settings.dart';
import 'ui/stats.dart';

final navKey = GlobalKey<NavigatorState>();

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  FlutterForegroundTask.initCommunicationPort();
  Service.init();
  await loadTheme();
  loadClasses();
  await Notify.init(onTap: (r) async {
    await handleNotificationResponse(r);
    if (r.actionId == null && r.payload != null) _openAlarm(jsonDecode(r.payload!) as Map);
  });
  final launch = await notifications.getNotificationAppLaunchDetails();
  runApp(const App());
  final p = launch?.notificationResponse?.payload;
  if (launch?.didNotificationLaunchApp == true && p != null) {
    WidgetsBinding.instance.addPostFrameCallback((_) => _openAlarm(jsonDecode(p) as Map));
  }
  if (await Local.service()) Service.start();
}

void _openAlarm(Map payload) {
  if (payload['alarm'] != true) return;
  navKey.currentState?.push(MaterialPageRoute(builder: (_) => AlarmScreen(payload: payload)));
}

ThemeData _theme(Brightness b) => ThemeData(
      colorSchemeSeed: accent,
      brightness: b,
      useMaterial3: true,
      scaffoldBackgroundColor: b == Brightness.dark ? const Color(0xFF0F1115) : null,
      cardTheme: CardThemeData(color: b == Brightness.dark ? const Color(0xFF171A21) : null, elevation: 0),
    );

class App extends StatelessWidget {
  const App({super.key});

  @override
  Widget build(BuildContext context) => WithForegroundTask(
        child: ValueListenableBuilder<ThemeMode>(
          valueListenable: themeMode,
          builder: (_, mode, _) => MaterialApp(
            title: 'Слухач',
            navigatorKey: navKey,
            debugShowCheckedModeBanner: false,
            themeMode: mode,
            theme: _theme(Brightness.light),
            darkTheme: _theme(Brightness.dark),
            home: const Home(),
          ),
        ),
      );
}

class Home extends StatefulWidget {
  const Home({super.key});

  @override
  State<Home> createState() => _HomeState();
}

class _HomeState extends State<Home> with WidgetsBindingObserver {
  int tab = 0;
  String link = '…';
  bool visible = true;

  @override
  void initState() {
    super.initState();
    FlutterForegroundTask.addTaskDataCallback(_onTask);
    WidgetsBinding.instance.addObserver(this);
  }

  @override
  void dispose() {
    FlutterForegroundTask.removeTaskDataCallback(_onTask);
    WidgetsBinding.instance.removeObserver(this);
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState s) => setState(() => visible = s == AppLifecycleState.resumed);

  void _onTask(Object data) {
    final d = data as Map;
    if (d['type'] == 'link' && mounted) setState(() => link = d['state'] as String);
    if (d['type'] == 'status' && link != 'на связи' && mounted) setState(() => link = 'на связи');
  }

  @override
  Widget build(BuildContext context) {
    final pages = [NowPage(link: link, active: visible && tab == 0), const EventsPage(), const RulesPage(), const StatsPage(), const SettingsPage()];
    return Scaffold(
      appBar: AppBar(
        title: const Text('Слухач', style: TextStyle(fontWeight: FontWeight.w800)),
        centerTitle: false,
        actions: [
          Padding(
            padding: const EdgeInsets.only(right: 14),
            child: Icon(Icons.circle, size: 12, color: link == 'на связи' ? ok : Colors.orangeAccent),
          ),
        ],
      ),
      body: SafeArea(top: false, child: IndexedStack(index: tab, children: pages)),
      bottomNavigationBar: NavigationBar(
        selectedIndex: tab,
        onDestinationSelected: (i) => setState(() => tab = i),
        labelBehavior: NavigationDestinationLabelBehavior.alwaysShow,
        destinations: const [
          NavigationDestination(icon: Icon(Icons.hearing_outlined), selectedIcon: Icon(Icons.hearing), label: 'Сейчас'),
          NavigationDestination(icon: Icon(Icons.graphic_eq_outlined), selectedIcon: Icon(Icons.graphic_eq), label: 'События'),
          NavigationDestination(icon: Icon(Icons.rule_outlined), selectedIcon: Icon(Icons.rule), label: 'Сценарии'),
          NavigationDestination(icon: Icon(Icons.insights_outlined), selectedIcon: Icon(Icons.insights), label: 'Статистика'),
          NavigationDestination(icon: Icon(Icons.settings_outlined), selectedIcon: Icon(Icons.settings), label: 'Настройки'),
        ],
      ),
    );
  }
}

// ------------------------------------------------------------------ Будильник на весь экран

class AlarmScreen extends StatelessWidget {
  final Map payload;

  const AlarmScreen({super.key, required this.payload});

  Future<void> _done(BuildContext context, String verdict) async {
    final id = payload['id'] as String;
    await notifications.cancel(id: id.hashCode & 0x7fffffff);
    if (id != 'local-test') {
      try {
        await Api.ack(id, verdict);
      } catch (_) {}
    }
    if (context.mounted) Navigator.of(context).pop();
  }

  @override
  Widget build(BuildContext context) => Scaffold(
        backgroundColor: const Color(0xFF7A1010),
        body: SafeArea(
          child: Padding(
            padding: const EdgeInsets.all(24),
            child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              const Spacer(),
              const Text('🚨', textAlign: TextAlign.center, style: TextStyle(fontSize: 90)),
              Text('${payload['rule']}', textAlign: TextAlign.center, style: const TextStyle(fontSize: 26, fontWeight: FontWeight.w800, color: Colors.white)),
              const SizedBox(height: 12),
              Text('${payload['text'] ?? ''}', textAlign: TextAlign.center, style: const TextStyle(fontSize: 20, color: Colors.white)),
              const Spacer(),
              SizedBox(
                height: 80,
                child: FilledButton(
                  style: FilledButton.styleFrom(backgroundColor: Colors.green.shade700),
                  onPressed: () => _done(context, 'ok'),
                  child: const Text('✅ Проснулся, иду в коридор', style: TextStyle(fontSize: 20)),
                ),
              ),
              const SizedBox(height: 12),
              SizedBox(
                height: 56,
                child: OutlinedButton(
                  onPressed: () => _done(context, 'false'),
                  child: const Text('❌ Ложная тревога', style: TextStyle(fontSize: 18, color: Colors.white)),
                ),
              ),
            ]),
          ),
        ),
      );
}
