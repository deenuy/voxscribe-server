import CoreAudio
import Foundation
// vol get|set <device name> <in|out> [value]
let A=CommandLine.arguments
func addr(_ s:AudioObjectPropertySelector,_ sc:AudioObjectPropertyScope)->AudioObjectPropertyAddress{AudioObjectPropertyAddress(mSelector:s,mScope:sc,mElement:0)}
var a=addr(kAudioHardwarePropertyDevices,kAudioObjectPropertyScopeGlobal); var n:UInt32=0
AudioObjectGetPropertyDataSize(1,&a,0,nil,&n); var ids=[AudioDeviceID](repeating:0,count:Int(n)/4); AudioObjectGetPropertyData(1,&a,0,nil,&n,&ids)
for id in ids { var nm:CFString="" as CFString; var s=UInt32(MemoryLayout<CFString>.size); var p=addr(kAudioObjectPropertyName,kAudioObjectPropertyScopeGlobal); AudioObjectGetPropertyData(id,&p,0,nil,&s,&nm)
 if (nm as String)==A[2] { var q=addr(kAudioDevicePropertyVolumeScalar,A[3]=="in" ? kAudioObjectPropertyScopeInput : kAudioObjectPropertyScopeOutput); var v:Float32=0; var z:UInt32=4
  if A[1]=="set" { v=Float32(A[4])!; AudioObjectSetPropertyData(id,&q,0,nil,4,&v) }
  AudioObjectGetPropertyData(id,&q,0,nil,&z,&v); print(A[2],A[3],v) } }
