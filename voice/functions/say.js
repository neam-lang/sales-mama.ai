// Speak one short dynamic line (e.g. "Nice to meet you, Mei") in the Inworld voice, for <Play> (ADR-0011).
// Public URL, but it answers only with the deployment's random SAY_TOKEN and at most 200 characters, so it
// cannot be used to spend Inworld credits by anyone who finds it.
exports.handler = async function (context, event, callback) {
  const res = new Twilio.Response();
  if (!event.k || event.k !== context.SAY_TOKEN) {
    res.setStatusCode(403);
    return callback(null, res);
  }
  const text = String(event.text || '').slice(0, 200);
  const r = await fetch('https://api.inworld.ai/tts/v1/voice', {
    method: 'POST',
    headers: { Authorization: `Basic ${context.INWORLD_KEY}`, 'Content-Type': 'application/json' },
    body: JSON.stringify({
      text, voiceId: context.INWORLD_VOICE, modelId: context.INWORLD_MODEL,
      audioConfig: { audioEncoding: 'MP3' },
    }),
  });
  const j = await r.json();
  res.appendHeader('Content-Type', 'audio/mpeg');
  res.setBody(Buffer.from(j.audioContent || '', 'base64'));
  return callback(null, res);
};
