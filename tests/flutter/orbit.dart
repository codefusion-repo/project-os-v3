import 'package:flame/game.dart';
import 'package:flame/events.dart';
import 'package:flutter/widgets.dart';

class Orbit extends FlameGame with TapCallbacks {
  double x = 0;
  bool tapped = false;

  @override
  void onTapDown(TapDownEvent event) => tapped = true;

  @override
  void update(double dt) {
    super.update(dt);
    x = (x + dt * 100) % 125;
  }

  @override
  void render(Canvas canvas) {
    super.render(canvas);
    canvas.drawColor(Color(tapped ? 0xff245644 : 0xff203040), BlendMode.src);
    canvas.drawCircle(
      Offset(30 + x, 90),
      14,
      Paint()..color = const Color(0xffffb853),
    );
  }
}
