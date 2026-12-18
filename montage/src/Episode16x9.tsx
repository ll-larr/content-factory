/**
 * Эпизод в исходном формате: отрезки встык, как это делала склейка на ffmpeg.
 *
 * `OffthreadVideo` отвечает за изображение. Тот же `AudioBed` сводит звук
 * обеих композиций, в том числе оригинал подтверждённого дубля.
 */
import React from 'react';
import {AbsoluteFill, OffthreadVideo, Sequence, staticFile, useVideoConfig} from 'remotion';
import '@fontsource/onest/cyrillic-400.css';
import '@fontsource/onest/cyrillic-600.css';
import {AudioBed} from './AudioBed';
import {Captions} from './Captions';
import {StillsTrack} from './StillsTrack';
import {WIDE_CAPTION_BAND, WIDE_HEIGHT} from './shortsBox';
import type {EpisodeProps} from './episodeMetadata';

export const Episode16x9: React.FC<EpisodeProps> = ({layout, duck, captions, schemaVersion}) => {
	const {height} = useVideoConfig();
	if (!layout) return null;

	// Субтитры включает КАРТОЧКА ЖАНРА, а не композиция: у познавательного в ней
	// стоит `always`, и раньше это обещание не исполнялось — 16:9 не умел их
	// вовсе. Полей у горизонтального кадра нет, поэтому текст всегда поверх.
	const scale = schemaVersion === 2 ? height / WIDE_HEIGHT : 1;
	const band = {top: WIDE_CAPTION_BAND.top * scale, height: WIDE_CAPTION_BAND.height * scale};
	const subs = captions ? <Captions voice={layout.captions} band={band} scale={scale} overlay /> : null;

	// Режим кадров: отрезков нет вовсе, эпизод держится на кадрах под озвучку.
	if (layout.mode === 'stills') {
		return (
			<AbsoluteFill style={{backgroundColor: 'black'}}>
				<StillsTrack
					stills={layout.stills}
					settings={layout.stillsSettings}
					fps={layout.fps}
				/>
				{subs}
				<AudioBed layout={layout} duck={duck} />
			</AbsoluteFill>
		);
	}

	return (
		<AbsoluteFill style={{backgroundColor: 'black'}}>
			{layout.segments.map((segment) => (
				<Sequence
					key={segment.n}
					from={segment.from}
					durationInFrames={segment.durationInFrames}
				>
					<OffthreadVideo src={staticFile(segment.file)} muted
						style={{width: '100%', height: '100%', objectFit: 'contain'}} />
				</Sequence>
			))}
			{subs}
			<AudioBed layout={layout} duck={duck} />
		</AbsoluteFill>
	);
};
