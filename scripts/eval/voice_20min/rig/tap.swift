import CoreAudio
import AudioToolbox
import Foundation
// tap <pid> <file>: records what one process plays. Each block: Double host seconds, UInt32 frames, then Float32 mono at 48 kHz.
let pid=pid_t(CommandLine.arguments[1])!; let path=CommandLine.arguments[2]; setbuf(stdout,nil)
func addr(_ s:AudioObjectPropertySelector)->AudioObjectPropertyAddress{AudioObjectPropertyAddress(mSelector:s,mScope:kAudioObjectPropertyScopeGlobal,mElement:0)}
var p=pid; var obj:AudioObjectID=0; var sz=UInt32(4); var a=addr(kAudioHardwarePropertyTranslatePIDToProcessObject)
print("translate",AudioObjectGetPropertyData(1,&a,UInt32(MemoryLayout<pid_t>.size),&p,&sz,&obj),obj)
let desc=CATapDescription(monoMixdownOfProcesses:[obj]); desc.uuid=UUID(); desc.muteBehavior = .unmuted; desc.name="vox eval tap"; desc.isPrivate=true
var tap:AudioObjectID=0; print("tap",AudioHardwareCreateProcessTap(desc,&tap),tap)
let d:[String:Any]=[kAudioAggregateDeviceNameKey:"Vox Eval Tap",kAudioAggregateDeviceUIDKey:"vox-eval-tap-\(getpid())",kAudioAggregateDeviceIsPrivateKey:true,kAudioAggregateDeviceMainSubDeviceKey:"BuiltInSpeakerDevice",kAudioAggregateDeviceSubDeviceListKey:[[kAudioSubDeviceUIDKey:"BuiltInSpeakerDevice"]],kAudioAggregateDeviceTapAutoStartKey:false,
 kAudioAggregateDeviceTapListKey:[[kAudioSubTapUIDKey:desc.uuid.uuidString,kAudioSubTapDriftCompensationKey:true]]]
var dev:AudioObjectID=0; print("dev",AudioHardwareCreateAggregateDevice(d as CFDictionary,&dev),dev)
var fmt=AudioStreamBasicDescription(); sz=UInt32(MemoryLayout<AudioStreamBasicDescription>.size); a=addr(kAudioTapPropertyFormat); AudioObjectGetPropertyData(tap,&a,0,nil,&sz,&fmt); print("format",fmt.mSampleRate,fmt.mChannelsPerFrame)
FileManager.default.createFile(atPath:path,contents:nil); let f=FileHandle(forWritingAtPath:path)!; let q=DispatchQueue(label:"w"); var tb=mach_timebase_info_data_t(); mach_timebase_info(&tb)
var proc:AudioDeviceIOProcID?; print("proc",AudioDeviceCreateIOProcIDWithBlock(&proc,dev,q){ _,inp,t,_,_ in
  let l=UnsafeMutableAudioBufferListPointer(UnsafeMutablePointer(mutating:inp)); guard let b=l.last, let m=b.mData else {return}
  var s=Double(t.pointee.mHostTime)*Double(tb.numer)/Double(tb.denom)/1e9; let ch=max(1,Int(b.mNumberChannels)); let n=Int(b.mDataByteSize)/4/ch; var c=UInt32(n); var out=Data(bytes:&s,count:8); out.append(Data(bytes:&c,count:4))
  let x=m.assumingMemoryBound(to:Float32.self); var y=[Float32](repeating:0,count:n); for i in 0..<n { y[i]=x[i*ch] }; y.withUnsafeBytes{ out.append(contentsOf:$0) }; f.write(out) })
print("start",AudioDeviceStart(dev,proc))
signal(SIGTERM,SIG_IGN); let src=DispatchSource.makeSignalSource(signal:SIGTERM,queue:.global()); src.setEventHandler{ AudioDeviceStop(dev,proc); AudioHardwareDestroyAggregateDevice(dev); AudioHardwareDestroyProcessTap(tap); print("gone"); exit(0) }; src.resume(); dispatchMain()
