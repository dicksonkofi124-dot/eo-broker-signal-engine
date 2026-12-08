# Optional local shadow export

This branch is based on the production revision 9756e2e, not develop/v3, to avoid importing unrelated model changes. It is disabled by default. EO_SHADOW_SOCKET must point to an absolute Unix datagram socket path inside a private owner-only directory; no TCP listener, raw websocket payload, credentials, or trade data is exported. No production installation or restart is authorized by this commit.

Events carry process epoch, monotonic sequence number (not monotonic clock), receipt timestamp, price, numeric asset ID, source and cumulative dropped-event count. Sample events mirror the production history append and include the original tick receipt time. DOM or unattributed events are omitted and count as drops. Socket operations are nonblocking best effort, errors are swallowed and sequence gaps expose losses; a receiver must invalidate affected windows. Numeric IDs 142 and 245 are reported by the operator as rotating spot EUR/USD IDs, not independently verified. Preserve auto selection and reset research continuity on ID transitions. This does not authenticate asset mapping or broker settlement.

Receiver implementation and end-to-end validation are still required. Never point the exporter to a public writable directory. Do not enable until receiver has been tested and separate restart approval obtained.
