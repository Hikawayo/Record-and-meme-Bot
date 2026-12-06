import React, { useEffect } from 'react';
import { createPortal } from 'react-dom';
import { ChevronLeft, ChevronRight, X } from 'lucide-react';

interface LightboxProps {
  src: string | null;
  alt?: string;
  onClose: () => void;
  onPrev?: () => void;
  onNext?: () => void;
  counter?: string;
}

export const Lightbox: React.FC<LightboxProps> = ({
  src,
  alt = 'preview',
  onClose,
  onPrev,
  onNext,
  counter,
}) => {
  useEffect(() => {
    if (!src) return;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      } else if (e.key === 'ArrowLeft' && onPrev) {
        e.preventDefault();
        onPrev();
      } else if (e.key === 'ArrowRight' && onNext) {
        e.preventDefault();
        onNext();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => {
      document.body.style.overflow = prevOverflow;
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [src, onClose, onPrev, onNext]);

  if (!src) return null;

  return createPortal(
    <div className="lightbox-backdrop" onClick={onClose} role="dialog" aria-modal="true">
      <button
        type="button"
        className="lightbox-close"
        onClick={(e) => {
          e.stopPropagation();
          onClose();
        }}
        aria-label="关闭大图"
      >
        <X size={20} />
      </button>

      {onPrev ? (
        <button
          type="button"
          className="lightbox-close"
          style={{ right: 'auto', left: 20, top: '50%', transform: 'translateY(-50%)' }}
          onClick={(e) => {
            e.stopPropagation();
            onPrev();
          }}
          aria-label="上一张"
        >
          <ChevronLeft size={22} />
        </button>
      ) : null}

      <img
        src={src}
        alt={alt}
        className="lightbox-img"
        onClick={(e) => e.stopPropagation()}
      />

      {onNext ? (
        <button
          type="button"
          className="lightbox-close"
          style={{ right: 20, top: '50%', transform: 'translateY(-50%)' }}
          onClick={(e) => {
            e.stopPropagation();
            onNext();
          }}
          aria-label="下一张"
        >
          <ChevronRight size={22} />
        </button>
      ) : null}

      {counter ? (
        <div
          style={{
            position: 'fixed',
            bottom: 20,
            left: '50%',
            transform: 'translateX(-50%)',
            padding: '4px 12px',
            borderRadius: 999,
            background: 'rgba(15, 23, 26, 0.72)',
            color: '#fff',
            fontSize: 13,
            pointerEvents: 'none',
          }}
        >
          {counter}
        </div>
      ) : null}
    </div>,
    document.body,
  );
};
