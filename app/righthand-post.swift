import Foundation
// righthand-post <notification name> [text]   posts a distributed notification (the optional text travels as its object)
let args = CommandLine.arguments
DistributedNotificationCenter.default().postNotificationName(.init(args[1]), object: args.count > 2 ? args[2] : nil, userInfo: nil, deliverImmediately: true)
