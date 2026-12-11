// Dump MID/GID (and the mall key) from the running OPENPOINT app.
//
// No packet capture involved: this hooks the app's own storage getters
// (tw.net.pic.m.openpoint.storage.c5.P0/n0) and the LoveFood token
// builder (oa.pb.b) inside the process on *your* rooted device, then
// prints the values to the Frida console for you to copy into
// `duskdeal setup import --mid <MID> --gid <GID>`.
//
// Requirements: rooted Android device/emulator with frida-server
// running, OPENPOINT app 5.76.0 logged in.
//
// Usage:
//   frida -U -f tw.net.pic.m.openpoint -l scripts/frida_dump_mid_gid.js
//   # then open the app's i珍食地圖 feature once
//
// Output is printed only to your local Frida console. Do not paste
// these values into chats, issues, or commits; put them straight
// into your local mall.env via `duskdeal setup import --mid/--gid`.

Java.perform(function () {
  var c5 = Java.use('tw.net.pic.m.openpoint.storage.c5');

  function hookStatic(cls, method, label) {
    try {
      var overload = cls[method].overload();
      overload.implementation = function () {
        var result = overload.call(cls);
        console.log(label + '=' + result);
        return result;
      };
    } catch (e) {
      console.log('[skip] could not hook ' + method + ': ' + e);
    }
  }

  hookStatic(c5, 'P0', 'MID');
  hookStatic(c5, 'n0', 'GID');
  hookStatic(c5, 'q0', 'VCODE');

  try {
    var pb = Java.use('oa.pb');
    var bOverload = pb.b.overload('java.lang.String', 'java.lang.String', 'boolean');
    bOverload.implementation = function (s1, s2, z) {
      var result = bOverload.call(pb, s1, s2, z);
      console.log('pb.b(z=' + z + ') MID_V=' + result);
      return result;
    };
  } catch (e) {
    console.log('[skip] could not hook oa.pb.b: ' + e);
  }

  try {
    var StringAdapter = Java.use('tw.net.pic.m.openpoint.util.StringAdapter');
    var getOverload = StringAdapter.get.overload('rm.b0');
    getOverload.implementation = function (b0) {
      var result = getOverload.call(StringAdapter, b0);
      var ordinal = -1;
      try { ordinal = b0.ordinal(); } catch (e) {}
      // ordinal 15 = mall key (pb.b), ordinal 4 = local SP key (na.tb.c)
      if (ordinal === 15 || ordinal === 4) {
        console.log('StringAdapter.get(ordinal=' + ordinal + ')=' + result);
      }
      return result;
    };
  } catch (e) {
    console.log('[skip] could not hook StringAdapter.get: ' + e);
  }

  console.log('[dump] hooks installed — now open i珍食地圖 in the app');
});
