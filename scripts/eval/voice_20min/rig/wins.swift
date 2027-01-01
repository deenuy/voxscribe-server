import CoreGraphics
import Foundation
// wins <app name>: the number of the app's largest window, or nothing. Its title is not read.
let wanted=CommandLine.arguments[1].lowercased(); var best=(0,0.0)
for w in CGWindowListCopyWindowInfo([.optionAll], kCGNullWindowID) as! [[String:Any]] {
 guard (w["kCGWindowOwnerName"] as? String ?? "").lowercased()==wanted, (w["kCGWindowLayer"] as? Int ?? 1)==0, let b=w["kCGWindowBounds"] as? [String:Any], let x=b["Width"] as? Double, let y=b["Height"] as? Double else {continue}
 if x*y>best.1 { best=(w["kCGWindowNumber"] as? Int ?? 0, x*y) } }
if best.0>0 { print(best.0) }
