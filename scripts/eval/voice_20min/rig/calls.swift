import CoreAudio
import Foundation
// Prints the programs that record from any microphone now: "<pid> <bundle id>".
func addr(_ s:AudioObjectPropertySelector)->AudioObjectPropertyAddress{AudioObjectPropertyAddress(mSelector:s,mScope:kAudioObjectPropertyScopeGlobal,mElement:0)}
var a=addr(kAudioHardwarePropertyProcessObjectList); var n:UInt32=0; AudioObjectGetPropertyDataSize(1,&a,0,nil,&n); var ids=[AudioObjectID](repeating:0,count:Int(n)/4); AudioObjectGetPropertyData(1,&a,0,nil,&n,&ids)
for id in ids { var on:UInt32=0; var z=UInt32(4); a=addr(kAudioProcessPropertyIsRunningInput); AudioObjectGetPropertyData(id,&a,0,nil,&z,&on); if on==0 {continue}
 var pid:pid_t=0; z=4; a=addr(kAudioProcessPropertyPID); AudioObjectGetPropertyData(id,&a,0,nil,&z,&pid); var b:Unmanaged<CFString>?; z=UInt32(MemoryLayout<CFString?>.size); a=addr(kAudioProcessPropertyBundleID); AudioObjectGetPropertyData(id,&a,0,nil,&z,&b); print(pid,(b?.takeRetainedValue() as String?) ?? "") }
