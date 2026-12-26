import 'package:flame/game.dart';
import 'package:flutter/widgets.dart';

import 'orbit.dart' show Orbit;

void main() {
  final first = Orbit();
  final other = Orbit()..pauseEngine();
  final show = ValueNotifier(false);
  runApp(
    Directionality(
      textDirection: TextDirection.ltr,
      child: Stack(
        children: [
          Row(
            children: [
              Expanded(
                child: ClipRect(
                  child: GameWidget(autofocus: false, game: first),
                ),
              ),
              Expanded(
                child: ValueListenableBuilder<bool>(
                  valueListenable: show,
                  builder: (_, visible, child) => visible
                      ? ClipRect(
                          child: GameWidget(autofocus: false, game: other),
                        )
                      : const SizedBox.expand(),
                ),
              ),
            ],
          ),
          Positioned(
            left: 0,
            top: 0,
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onTap: () => show.value = true,
              child: const SizedBox(width: 60, height: 60),
            ),
          ),
        ],
      ),
    ),
  );
}
