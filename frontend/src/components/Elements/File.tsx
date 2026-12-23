import { getSafeElementUrl } from '@/lib/safeElementUrl';

import { type IFileElement } from '@chainlit/react-client';

import { Attachment } from '@/components/chat/MessageComposer/Attachment';

const FileElement = ({ element }: { element: IFileElement }) => {
  if (!element.url) {
    return null;
  }

  const attachment = <Attachment name={element.name} mime={element.mime!} />;
  const safeUrl = getSafeElementUrl(element.url);

  if (!safeUrl) {
    return <span className={`${element.display}-file`}>{attachment}</span>;
  }

  return (
    <a
      className={`${element.display}-file no-underline`}
      download={element.name}
      href={safeUrl}
      target="_blank"
      rel="noopener noreferrer"
    >
      {attachment}
    </a>
  );
};

export { FileElement };
