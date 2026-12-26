import 'dart:async';
import 'dart:js_interop';

import 'package:flame/game.dart';
import 'package:flutter/widgets.dart';

@JS('luchtarQA')
external set _command(JSFunction? callback);

@JS('document.hasFocus')
external bool _hasFocus();

bool _mounted(FlameGame game) =>
    game.isMounted && game.widgetBuildContext?.mounted == true;

FlameGame? _mountedGame() {
  final games = <FlameGame>[];
  void visit(Element element) {
    if (element is StatefulElement && element.state is GameWidgetState) {
      final game = (element.state as GameWidgetState).currentGame;
      if (game is FlameGame && _mounted(game)) {
        games.add(game);
      }
    }
    element.visitChildren(visit);
  }

  WidgetsBinding.instance.rootElement?.visitChildren(visit);
  return games.length == 1 ? games.single : null;
}

void attachFlame() {
  final session = _Session();
  WidgetsBinding.instance.addObserver(session);
  _command = session.control.toJS;
}

class _Session with WidgetsBindingObserver {
  static const _id = String.fromEnvironment('LUCHTAR_QA_SESSION');
  FlameGame? _target;
  Timer? _expiry;
  bool _closed = false;
  bool _ownsPause = false;
  int _steps = 0;

  String control(String id, String action, double ticks) {
    if (_closed || _id.isEmpty || id != _id) return 'stale';
    final game = _mountedGame();
    if (!_hasFocus() || (_target != null && !identical(_target, game))) {
      _close();
      return 'stale';
    }
    if (game == null) return 'unavailable';
    if (_target == null && action != 'bind') return 'unbound';
    _target = game;
    if (game.paused != _ownsPause) {
      _close();
      return 'external';
    }
    switch (action) {
      case 'status':
        return _state;
      case 'bind':
        break;
      case 'pause':
        if (!_ownsPause) {
          game.pauseEngine();
          _ownsPause = true;
        }
      case 'step':
        if (!_ownsPause ||
            !ticks.isFinite ||
            ticks < 1 ||
            ticks > 60 ||
            ticks != ticks.truncate()) {
          return 'invalid';
        }
        for (var i = 0; i < ticks; i++) {
          if (!game.paused || !game.isMounted || _closed) return 'stale';
          game.stepEngine(stepTime: 1 / 60);
          _steps++;
        }
      case 'resume':
        _resume(game);
      case 'close':
        _close();
        return 'closed';
      default:
        return 'unsupported';
    }
    _expiry?.cancel();
    _expiry = Timer(const Duration(seconds: 30), _close);
    return _state;
  }

  String get _state => '${_ownsPause ? "paused" : "normal"}:$_steps';

  void _resume(FlameGame game) {
    if (_ownsPause && game.paused) game.resumeEngine();
    _ownsPause = false;
  }

  void _close() {
    if (_closed) return;
    _closed = true;
    _expiry?.cancel();
    _command = null;
    WidgetsBinding.instance.removeObserver(this);
    final game = _target;
    // Discovery can become ambiguous while we still own the first game's pause.
    if (game != null && _mounted(game)) _resume(game);
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state != AppLifecycleState.resumed) _close();
  }
}
